from __future__ import annotations

import copy
import re
from dataclasses import replace
from datetime import date
from pathlib import Path, PurePath
from typing import Any, Callable
from urllib.parse import urlsplit

from playwright.sync_api import Frame, Locator, Page

from .answer_engine import AnswerEngine
from .ai.form_agent_v2 import (
    STRUCTURED_KINDS,
    action_compatible,
    classify_intent,
    is_boolean_intent,
    dependency_hint,
    language_level_option,
    level_is_fluent,
    looks_like_degree_options,
    looks_like_salutation_options,
    not_applicable_option,
    plan_from_profile_object,
    refers_to_prior_employment,
    semantic_compatible,
)
from .database import Database
from .action_words import forward_alternation
from .exceptions import ManualCheckpoint, SkipCurrentJob
from .models import AnswerRequest, DetectedField, FileBundle, JobContext
from .pdf_writer import pdf_rendition
from .utils import (
    canonical_country_option,
    distinctive_tokens as _distinctive_tokens,
    find_option,
    looks_like_country_option_list,
    normalize_text,
    semantic_search_terms,
    semantically_equivalent,
    stable_hash,
)
from ... import obs

Scope = Page | Frame



_JS_DIR = Path(__file__).resolve().parent / "js"
_JS_CACHE: dict[str, str] = {}


def _browser_script(name: str) -> str:
    """Load a page script from ``local_engine/js`` (read once, then cached).

    These scripts used to live as multi-thousand-line string literals inside
    this module. As plain .js files they can be linted, diffed and reviewed
    like the code they are -- which matters, because every field-detection
    defect this project has shipped lived in exactly that script.
    """
    cached = _JS_CACHE.get(name)
    if cached is None:
        cached = (_JS_DIR / name).read_text(encoding="utf-8")
        _JS_CACHE[name] = cached
    return cached


#: The only intents allowed to write into a cover-letter box.
COVER_LETTER_INTENTS = frozenset({
    "COVER_LETTER", "MOTIVATION_LETTER", "WHY_THIS_ROLE", "WHY_THIS_COMPANY",
    "ADDITIONAL_INFORMATION", "FREE_TEXT_COVER_LETTER",
})


#: Countries that write a date month-first. Everywhere else the fallback below
#: stays day-first, which is what it has always been.
_MONTH_FIRST_COUNTRIES = frozenset({"united states", "canada"})


def _format_birth_date_for_field(value: str, field, location: str = "") -> str:
    """Format canonical YYYY-MM-DD DOB for the current control.

    The hint is read from the LABEL as well as the placeholder, because an
    American form usually writes the format in its label -- "Date of Birth
    (MM/DD/YYYY)" -- and leaves the input bare. Without that, 15/01/2000 goes
    into a month-first field, where month 19 is either rejected outright or,
    worse, silently accepted as a different date.

    With no hint at all, the role's own country decides.
    """
    if not value:
        return value
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(value).strip())
    if not m:
        return value
    yyyy, mm, dd = m.groups()
    input_type = str(getattr(field, "input_type", "") or "").lower()
    # ONLY A NATIVE DATE INPUT IS OWED ISO.
    #
    # `kind == "date"` is this engine's CLASSIFICATION, and it is given to any
    # text box whose label writes a date format -- which is precisely the box
    # that needs the format converted. Returning ISO for it put 2000-01-15
    # into Infoniqa's "Birthday (MM/DD/YYYY)", the site answered "Date of
    # birth must be a valid date", and Next stayed blocked on an otherwise
    # complete form. The browser's own type=date is the one control that
    # requires ISO, and it says so itself.
    if input_type == "date":
        return f"{yyyy}-{mm}-{dd}"
    hint = " ".join(
        str(getattr(field, name, "") or "")
        for name in ("placeholder", "label", "context_text", "format_hint")
    ).lower()
    if "mm/dd/yyyy" in hint or "mm/dd/yy" in hint:
        return f"{mm}/{dd}/{yyyy}"
    if "dd.mm.yyyy" in hint or "tt.mm.jjjj" in hint:
        return f"{dd}.{mm}.{yyyy}"
    if "dd/mm/yyyy" in hint or "dd/mm/yy" in hint:
        return f"{dd}/{mm}/{yyyy}"
    if "yyyy-mm-dd" in hint or "jjjj-mm-tt" in hint:
        return f"{yyyy}-{mm}-{dd}"
    try:
        from app.country_pay import country_of

        if country_of(location) in _MONTH_FIRST_COUNTRIES:
            return f"{mm}/{dd}/{yyyy}"
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "birth_date_country_format")
    return f"{dd}/{mm}/{yyyy}"


#: Month names the CV rows are written in, and the ones an ATS is likely to
#: echo back. Index 0 is unused so the list reads 1..12.
_MONTH_NAMES: tuple[tuple[str, ...], ...] = (
    (),
    ("january", "jan", "januar", "ocak", "enero", "janvier", "gennaio", "januari"),
    ("february", "feb", "februar", "subat", "şubat", "febrero", "fevrier", "febbraio", "februari"),
    ("march", "mar", "marz", "märz", "mart", "marzo", "mars"),
    ("april", "apr", "nisan", "abril", "avril", "aprile"),
    ("may", "mai", "mayis", "mayıs", "mayo", "maggio", "mei"),
    ("june", "jun", "juni", "haziran", "junio", "juin", "giugno"),
    ("july", "jul", "juli", "temmuz", "julio", "juillet", "luglio"),
    ("august", "aug", "agustos", "ağustos", "agosto", "aout", "août", "augustus"),
    ("september", "sep", "sept", "eylul", "eylül", "septiembre", "septembre", "settembre"),
    ("october", "oct", "okt", "oktober", "ekim", "octubre", "octobre", "ottobre"),
    ("november", "nov", "kasim", "kasım", "noviembre", "novembre"),
    ("december", "dec", "dez", "dezember", "aralik", "aralık", "diciembre", "decembre", "dicembre"),
)


def _parse_history_date(value: str) -> tuple[int, int, int] | None:
    """(year, month, day) from any shape a CV row is written in.

    Month and day are 0 when the source did not say. The profile writes
    "April 2025" for employment and "01/01/2020" for education, and an ATS
    asks for whichever shape it likes.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return None
    iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        return int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
    dmy = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text)
    if dmy:
        first, second, year = int(dmy.group(1)), int(dmy.group(2)), int(dmy.group(3))
        # DD/MM/YYYY unless the first number can only be a month.
        if first > 12:
            return year, second, first
        if second > 12:
            return year, first, second
        return year, second, first
    my = re.fullmatch(r"(\d{1,2})[/.\-](\d{4})", text)
    if my:
        return int(my.group(2)), int(my.group(1)), 0
    ym = re.fullmatch(r"(\d{4})[/.\-](\d{1,2})", text)
    if ym:
        return int(ym.group(1)), int(ym.group(2)), 0
    year_only = re.fullmatch(r"(\d{4})", text)
    if year_only:
        return int(year_only.group(1)), 0, 0
    lowered = normalize_text(text)
    year_match = re.search(r"\b((?:19|20)\d{2})\b", lowered)
    if not year_match:
        return None
    year = int(year_match.group(1))
    for index, names in enumerate(_MONTH_NAMES):
        if index and any(re.search(rf"(?:^|\s){name}", lowered) for name in names):
            return year, index, 0
    return year, 0, 0


def _same_calendar_date(current: str, expected: str) -> bool:
    """Do two written dates name the same day?

    A date control answers in ITS OWN format. Ashby's picker was given
    2026-09-03 and re-rendered "09/03/2026" on blur; compared as strings that
    is a mismatch, so a field that had been filled correctly was reported
    empty and a required control ended the application.

    "09/03/2026" is 3 September read one way and 9 March read the other, and
    nothing in the DOM says which. Both readings are accepted, because this
    is confirming a value we have just written rather than deciding one: the
    only question is whether the widget kept what it was given.

    A component the source did not state is a wildcard, so a month-only
    control reporting "09/2026" still confirms a day in September 2026.
    """
    want = _parse_history_date(expected)
    if not want:
        return False
    candidates: list[tuple[int, int, int]] = []
    got = _parse_history_date(current)
    if got:
        candidates.append(got)
    swapped = re.fullmatch(
        r"\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\s*", str(current or "")
    )
    if swapped:
        first, second, year = (int(part) for part in swapped.groups())
        if first <= 12 and second <= 12:
            candidates.append((year, first, second))
    for candidate in candidates:
        if all(
            left == 0 or right == 0 or left == right
            for left, right in zip(candidate, want)
        ):
            return True
    return False


def _format_history_date_for_field(value: str, field) -> str:
    """Reshape a CV date to the shape THIS control asks for.

    A Workday education card asks "From (YYYY)" and an employment card asks
    "From (MM/YYYY)". Handing either the stored "01/01/2020" or "April 2025"
    fails their validation, and the row is then reported as incomplete on a
    page that says an unreviewed profile loses the opportunity.
    """
    parsed = _parse_history_date(value)
    if not parsed:
        return str(value or "")
    year, month, day = parsed
    kind = str(getattr(field, "kind", "") or "").casefold()
    input_type = str(getattr(field, "input_type", "") or "").casefold()
    if kind == "date" or input_type == "date":
        return f"{year:04d}-{month or 1:02d}-{day or 1:02d}"
    hint = normalize_text(" ".join(
        str(getattr(field, name, "") or "")
        for name in ("label", "placeholder", "context_text")
    ))
    if re.search(r"\bdd\s*[/.\-]\s*mm\s*[/.\-]\s*yyyy\b", hint):
        return f"{day or 1:02d}/{month or 1:02d}/{year:04d}"
    if re.search(r"\bmm\s*[/.\-]\s*dd\s*[/.\-]\s*yyyy\b", hint):
        return f"{month or 1:02d}/{day or 1:02d}/{year:04d}"
    if re.search(r"\bmm\s*[/.\-]\s*yyyy\b", hint) or re.search(r"\bmm\s*[/.\-]\s*yy\b", hint):
        return f"{month or 1:02d}/{year:04d}"
    if re.search(r"\byyyy\s*[/.\-]\s*mm\b", hint):
        return f"{year:04d}-{month or 1:02d}"
    if re.search(r"\byyyy\b", hint) and not re.search(r"\bmm\b", hint):
        return f"{year:04d}"
    return str(value or "")


class _FieldUnrecoverable(Exception):
    """Internal signal: a single field could not be filled after retrying.

    Never leaves this module uncaught -- fill_visible_form turns it into
    either a skip (optional field) or a ManualCheckpoint (required field),
    both of which are handled by the existing job-recovery flow instead of
    killing the run.
    """


#: A <select> that offers nothing but its own placeholder. Written out
#: without the `x` flag, which JavaScript does not have.
_EMPTY_SELECT_JS = r"""
el => {
  if (String(el.tagName || '').toLowerCase() !== 'select') return false;
  const placeholder = new RegExp(
    '^[\\s\\-\u2013\u2014]*(select|select one|choose|choose one|please select'
    + '|pick one|none|bitte auswahlen|bitte ausw\u00e4hlen|seciniz|se\u00e7iniz'
    + '|selecteer|seleccione|selezionare|choisir|s\u00e9lectionner)'
    + '[\\s\\-\u2013\u2014.:]*$', 'i');
  const real = [...(el.options || [])].filter(o => {
    const t = String(o.textContent || '').replace(/\s+/g, ' ').trim();
    const v = String(o.value || '').trim();
    if (!t && !v) return false;
    return !placeholder.test(t);
  });
  return real.length === 0;
}
"""


class FormEngine:
    """DOM-driven form reader/filler shared by all ATS adapters.

    The engine always processes the first unanswered field in DOM order, fills
    it, rescans the page, and verifies the actual state before moving on. This
    prevents the previous failure mode where a radio click was attempted but the
    automation continued as if the answer had been accepted.
    """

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
        #: Optional questions the planner DECIDED to leave blank, as opposed
        #: to ones it merely failed to reach. `_deferred_operations` collects
        #: both -- a bounded-retry give-up lands there too -- so the coverage
        #: gate cannot use it to tell "answered by leaving it empty" from
        #: "never answered". These are the deliberate ones.
        self._resolved_blank_operations: set[str] = set()
        self._logged_suppressed_operations: set[str] = set()
        self._file_upload_receipts: dict[str, str] = {}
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
        # V66: live option discovery + semantic plans are cached only for the
        # current application session.  Options are refreshed after a rerender
        # because conditional ATS controls can change their visible choices.
        self._agent_live_option_cache: dict[str, list[str]] = {}
        self._agent_plan_attempts: dict[str, int] = {}
        # V70 repeatable collection state.  ATSs such as RecruitCRM expose
        # Language/Proficiency rows with a small "+" button and only mount the
        # next row after the previous one is valid.  Keep the canonical profile
        # beside the form engine so these deterministic collections do not depend
        # on an LLM/provider being available.
        self.profile_data: dict[str, Any] = {}
        self._repeatable_expand_attempts: dict[str, int] = {}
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
        """Drop observations that may be stale after direct browser edits."""
        self._shadow_field_cache = []
        self._shadow_field_cache_url = ""
        self._shadow_field_cache_control_count = -1
        self._shadow_field_cache_hits = 0
        self._agent_live_option_cache.clear()
        self._agent_plan_attempts.clear()
        self._deferred_operations.clear()
        self._unresolved_question_operations.clear()
        self._resolved_blank_operations.clear()
        self._prefill_decisions.clear()
        self._profile_identity_rescue_attempts.clear()
        self._core_contact_rescue_attempts.clear()
        self._repeatable_expand_attempts.clear()
        self._repeatable_completed.clear()
        self._phone_country_ready = False
        print("      [MANUAL-RESUME] stale field/option caches cleared; DOM will be rescanned")

    def _invalidate_dom_generation(self, reason: str = "rerender") -> None:
        """Forget locator-derived observations after a framework rerender.

        Oracle Recruiting and several React ATS widgets replace the control
        node after a country/option click.  Losing that old node is not answer
        rejection; all verification must continue against the new generation.
        Session receipts and answer attempts deliberately remain intact.
        """
        # A rerender means the cached extraction describes nodes that no
        # longer exist; drop it so the next call re-reads the DOM.
        self._extract_cache = None
        self._profile_barrier_clean_at = None
        self._shadow_field_cache = []
        self._shadow_field_cache_url = ""
        self._shadow_field_cache_control_count = -1
        self._shadow_field_cache_hits = 0
        self._agent_live_option_cache.clear()
        try:
            self._scope = self._select_scope()
        except Exception:
            self._scope = self.page
        print(f"      [DOM-GENERATION] {reason}; live controls will be re-observed")

    @staticmethod
    def _strongly_unsuitable_title(title: str) -> bool:
        value = normalize_text(title)
        markers = (
            "schnupperpraktikum", "schulerpraktikum", "schülerpraktikum",
            "schulpraktikum", "pupil internship", "school internship",
            "ausbildung", "auszubildende", "apprenticeship", "lehrstelle",
        )
        return any(normalize_text(marker) in value for marker in markers)

    @staticmethod
    def _guardian_required(fields: list[DetectedField]) -> bool:
        markers = (
            "erziehungsberechtigten", "erziehungsberechtigter",
            "parent guardian", "parent/guardian", "guardian name",
            "legal guardian", "parental consent",
        )
        for field in fields:
            text = normalize_text(f"{field.label} {field.context_text}")
            if field.required and any(normalize_text(marker) in text for marker in markers):
                return True
        return False

    def _answer_for_field(
        self,
        field: DetectedField,
        *,
        allow_prompt: bool,
    ) -> str | None:
        if field.kind == "password":
            credentials = self.answer_engine.profile.credentials_for(self.page.url)
            answer = credentials.get("password")
            if not answer and allow_prompt:
                raise ManualCheckpoint(
                    "Bu site parola istiyor. data/secrets.json ekle veya tarayıcıda manuel giriş yap.",
                    code="credentials_required",
                )
            return answer

        answer = self._file_answer(field)
        if answer is not None:
            return answer

        # V74 LONG-TEXT DOMAIN OWNER. Cover/motivation fields are not generic
        # learned questions. A stale Yes/No answer from an adjacent decision
        # control must never be allowed to own this textarea. Generate the
        # already-configured company/role-specific letter locally, before DB or
        # provider-backed answer paths are considered.
        if self._is_cover_letter_field(field):
            return self.answer_engine.profile.cover_letter_text(
                company=self.job.company,
                title=self.job.title,
                description=self.job.description,
            )

        # V63 semantic firewall: boring profile facts never go through learned
        # DB/LLM text generation.  This prevents cross-field contamination such
        # as a cover letter being written into Address or a surname into Email.
        semantic = self._semantic_profile_kind(field)
        if semantic:
            deterministic = self._deterministic_profile_answer(field)
            if deterministic is not None:
                return deterministic
            # Missing identity/contact fact must fail closed rather than being
            # invented by the answer engine. Optional identity fields are simply
            # left blank by the ordered loop.
            return None

        candidate = self.answer_engine.answer(
            AnswerRequest(
                label=field.label,
                field_type=field.kind,
                options=field.options,
                required=field.required,
                context_text=field.context_text,
            ),
            self.job,
            allow_prompt=allow_prompt,
        )
        if candidate is not None and str(candidate).strip() and not self._answer_shape_safe(field, str(candidate)):
            print(f"      [SEMANTIC-GUARD] unsafe deterministic/learned answer rejected: {field.label}")
            return None
        return candidate

    #: Captions a control writes on its own answer buttons. They travel in the
    #: same context text as the question and must never become the label.
    _ANSWER_CAPTION_WORDS = {
        "yes", "no", "evet", "hayir", "ja", "nee", "nein", "oui", "non",
        "si", "sim", "nao", "tak", "ano", "ne", "kylla", "ei", "true",
        "false", "select", "select one", "choose", "choose one", "sec",
        "seciniz", "auswahlen", "select an option", "n a", "na",
    }

    @staticmethod
    def _context_question_label(field: DetectedField) -> str:
        """Recover a useful question from section context for unlabeled controls."""
        raw = re.sub(r"\s+", " ", str(field.context_text or "")).strip()
        if not raw:
            return ""
        candidates = re.findall(
            r"([^|]{3,260}?(?:\?|:)(?=\s*(?:\||$)))",
            raw,
            flags=re.I,
        )
        if not candidates:
            # A QUESTION MARK IS NOT ALWAYS THE END OF ITS SEGMENT.
            #
            # Helion's export-control toggle asks '...are you a "U.S. person"?'
            # and then spends four more lines defining the term, so the
            # end-anchored search above found nothing. The split fallback then
            # took the LAST segment of the context -- the toggle's own "No"
            # button -- and the control went to the classifier labelled "No".
            # Reading a US-person question from the neighbouring visa text, it
            # answered Yes for an applicant who is not a US person.
            #
            # A segment that contains a question mark IS the question, however
            # long its definitions run: the model has to see all of it.
            asked = [
                part.strip() for part in raw.split("|")
                if "?" in part and len(part.strip()) >= 12
            ]
            if asked:
                candidates = asked
        if not candidates:
            parts = [part.strip() for part in raw.split("|") if part.strip()]
            candidates = [
                part for part in parts
                if 3 <= len(part) <= 220
                and normalize_text(part) not in {"required", "optional"}
            ]
        bad = re.compile(
            r"privacy policy|cookie|job description|location|department|employment type",
            re.I,
        )
        for candidate in reversed(candidates[-12:]):
            cleaned = FormEngine._clean_label(candidate)
            if not cleaned or bad.search(cleaned):
                continue
            # A toggle's own captions sit in the same context blob as the
            # question. They are the ANSWER vocabulary and can never be the
            # question -- a control labelled "No" is a control with no label.
            if normalize_text(cleaned) in FormEngine._ANSWER_CAPTION_WORDS:
                continue
            return cleaned
        return ""

    @staticmethod
    def _is_stepper_pseudo_option(value: Any) -> bool:
        token = normalize_text(str(value or ""))
        raw = str(value or "").strip()
        return raw in {"+", "-", "−", "–", "—", "＋"} or token in {
            "increment", "decrement", "increase", "decrease",
            "plus", "minus", "add", "subtract",
        }

    @staticmethod
    def _agent_option_semantic_key(field: DetectedField) -> str:
        return "semantic:" + "|".join((
            normalize_text(field.label),
            normalize_text(field.kind),
        ))

    @staticmethod
    def _agent_options_need_probe(field: DetectedField) -> bool:
        if field.kind not in STRUCTURED_KINDS:
            return False
        options = [str(x).strip() for x in list(field.options or []) if str(x).strip()]
        meaningful = [
            x for x in options
            if normalize_text(x) not in {
                "select", "select one", "select an option", "choose one",
                "please select", "selecteer een optie", "kies een optie",
            }
            and not FormEngine._is_stepper_pseudo_option(x)
        ]
        # Never click a radio/checkbox merely to observe it: that would mutate
        # the application before a decision. Native/custom dropdowns are safe to
        # open and close without selecting an option.
        return field.kind in {"select", "combobox"} and len(meaningful) < 2

    def _discover_live_options(self, field: DetectedField) -> list[str]:
        """Open ONLY the current structured control and read visible options.

        This is observation, not decision/execution: no option is clicked.  The
        old engine frequently sent ``options=[]`` to AI for React/MUI/WIZ
        comboboxes, making even a perfect model unable to know that ``Other``
        existed.  V66 gives the planner the browser's real choices first.
        """
        if field.kind not in STRUCTURED_KINDS:
            return list(field.options or [])
        cache_key = f"{field.fingerprint}:{normalize_text(field.value)}"
        semantic_key = self._agent_option_semantic_key(field)
        cached = (
            self._agent_live_option_cache.get(cache_key)
            or self._agent_live_option_cache.get(semantic_key)
        )
        if cached:
            return list(cached)

        target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
        if not target.count():
            return list(field.options or [])

        options: list[str] = []
        # Native select/radio values are cheap and should not be opened.
        try:
            tag = str(target.evaluate("el => String(el.tagName||'').toLowerCase()") or "")
        except Exception:
            tag = ""
        if tag == "select":
            try:
                options = [str(x).strip() for x in target.locator("option").all_text_contents() if str(x).strip()]
            except Exception:
                options = []
        elif field.kind in {"radio", "checkbox_group"} and field.options:
            options = list(field.options)
        else:
            try:
                target_meta = dict(target.evaluate(
                    r"""
                    el => {
                      const r=el.getBoundingClientRect();
                      const ids=[el.getAttribute('aria-controls'),el.getAttribute('aria-owns')]
                        .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean);
                      return {ids,x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
                    }
                    """
                ) or {})
            except Exception:
                target_meta = {}
            try:
                target.scroll_into_view_if_needed(timeout=700)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_discover_live_options")
            opened = False
            try:
                target.click(force=True, timeout=1000)
                opened = True
            except Exception:
                try:
                    target.press("Space", timeout=650)
                    opened = True
                except Exception:
                    opened = False
            if opened:
                try:
                    self.page.wait_for_timeout(80)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_discover_live_options")
                try:
                    rows = self._scope.evaluate(
                        r"""
                        meta => {
                          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                          const visible=el=>{
                            if(!el) return false;
                            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                            return r.width>2 && r.height>2 && s.display!=='none'
                              && s.visibility!=='hidden' && Number(s.opacity||1)>0;
                          };
                          // A LIST OF WHAT YOU ALREADY CHOSE IS NOT A MENU.
                          //
                          // Workday renders a committed multiselect answer as
                          // <ul role="listbox" data-automation-id="selectedItemList">
                          //   <div role="option" data-automation-id="selectedItem">
                          // -- the same two roles a real popup uses. That list
                          // sits beside its input, so the proximity score below
                          // handed the Phone Number box the country code's own
                          // chip: the engine then looked for 5301234566 among
                          // ['Türkiye (+90)'] and stopped the application for a
                          // human. Every multiselect does this (react-select
                          // multiValue, Ant selection-item); the honest signal
                          // is the word the author used, "selected".
                          const CHOSEN='[data-automation-id*="selectedItem" i],'
                            +'[class*="selectedItem" i],[class*="selected-item" i],'
                            +'[class*="multiValue" i],[class*="multi-value" i],'
                            +'[class*="selection-item" i]';
                          const alreadyChosen=el=>{
                            if(!el) return false;
                            try{ return !!(el.matches?.(CHOSEN) || el.closest?.(CHOSEN)); }
                            catch(_){ return false; }
                          };
                          const containers=[...document.querySelectorAll(
                            '[role="listbox"],[role="menu"],[data-radix-popper-content-wrapper],'
                            +'[class*="popover" i],[class*="dropdown" i],[class*="select-menu" i],'
                            +'[class*="menu-list" i],[class*="autocomplete" i]'
                          )].filter(el=>visible(el) && !alreadyChosen(el));
                          const ids=new Set((meta?.ids||[]).map(String));
                          const referenced=containers.filter(el=>el.id && ids.has(el.id));
                          let roots=referenced;
                          if(!roots.length && meta && Number.isFinite(meta.bottom)){
                            const scored=containers.map(el=>{
                              const r=el.getBoundingClientRect();
                              const overlap=Math.max(0, Math.min(r.right,meta.right)-Math.max(r.left,meta.x));
                              const xRatio=overlap/Math.max(1,Math.min(r.width,meta.width));
                              const vertical=Math.min(Math.abs(r.top-meta.bottom),Math.abs(r.bottom-meta.y));
                              const near=vertical<=Math.max(240,innerHeight*.35);
                              const score=(xRatio*1000)+(near?500:0)-vertical;
                              return {el,score};
                            }).filter(row=>row.score>100);
                            scored.sort((a,b)=>b.score-a.score);
                            if(scored.length) roots=[scored[0].el];
                          }
                          // Fail closed: global document options can belong to
                          // a different open dropdown and must never be merged.
                          if(!roots.length) return [];
                          const out=[];
                          const seen=new Set();
                          for(const root of roots.slice(0,1)){
                            const nodes=[...root.querySelectorAll(
                              '[role="option"],[role="menuitemradio"],[role="menuitem"],'
                              +'[data-value],li,[class*="option" i]'
                            )].filter(visible);
                            for(const node of nodes){
                              if(alreadyChosen(node)) continue;
                              const t=clean(node.innerText||node.textContent||node.getAttribute('aria-label'));
                              if(!t || t.length>180) continue;
                              const n=t.toLowerCase();
                              if(seen.has(n)) continue;
                              seen.add(n); out.push(t);
                            }
                          }
                          return out;
                        }
                        """,
                        target_meta,
                    ) or []
                    options = [str(x).strip() for x in rows if str(x).strip()]
                except Exception:
                    options = []
                try:
                    self.page.keyboard.press("Escape")
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_discover_live_options")

        # Merge extractor options first, then live observations, keeping order.
        merged: list[str] = []
        seen: set[str] = set()
        for item in [*list(field.options or []), *options]:
            raw = str(item or "").strip()
            key = normalize_text(raw)
            if raw and key and key not in seen and not self._is_stepper_pseudo_option(raw):
                seen.add(key)
                merged.append(raw)
        if merged:
            self._agent_live_option_cache[cache_key] = merged
            self._agent_live_option_cache[semantic_key] = merged
            if len(merged) != len(list(field.options or [])):
                print(f"      [FORM-AGENT] live options discovered: {field.label[:80]} -> {len(merged)}")
        return merged

    #: Month names in the languages these forms use, normalised.
    _MONTH_NAMES = {
        "january", "february", "march", "april", "may", "june", "july",
        "august", "september", "october", "november", "december",
        "januar", "februar", "marz", "april", "mai", "juni", "juli",
        "august", "september", "oktober", "november", "dezember",
        "ocak", "subat", "mart", "nisan", "mayis", "haziran", "temmuz",
        "agustos", "eylul", "ekim", "kasim", "aralik",
        "janvier", "fevrier", "mars", "avril", "mai", "juin", "juillet",
        "aout", "septembre", "octobre", "novembre", "decembre",
        "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
        "agosto", "septiembre", "octubre", "noviembre", "diciembre",
        "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno",
        "luglio", "agosto", "settembre", "ottobre", "novembre", "dicembre",
        # Abbreviated forms. The captured failure that motivated this whole
        # check reported `seçenekler=['Jan...`, so the full-name set alone did
        # not match the very case it was written for. Most pickers render the
        # short form; a few append a period.
        "jan", "feb", "mar", "apr", "may", "jun",
        "jul", "aug", "sep", "sept", "oct", "nov", "dec",
        "oca", "sub", "nis", "haz", "tem", "agu", "eyl", "eki", "kas", "ara",
        "mrz", "mai", "okt", "dez",
        "janv", "fevr", "avr", "juin", "juil", "aou", "dec",
    }

    @classmethod
    def _is_calendar_part(cls, options: list[str]) -> str:
        """Return "month", "year" or "" for a date-picker's own control.

        A calendar renders its month and year pickers as ordinary selects. The
        engine saw one of them as the question's answer control and wrote
        "Immediately" into a list of month names - the question itself ("When
        are you available to start working with us?") is answered by clicking a
        day, not by typing into the widget's furniture.
        """
        values = [normalize_text(str(x)) for x in (options or []) if str(x).strip()]
        if len(values) < 4:
            return ""
        months = sum(1 for value in values if value in cls._MONTH_NAMES)
        if months >= max(4, int(len(values) * 0.6)):
            return "month"
        years = sum(
            1 for value in values
            if value.isdigit() and 1900 <= int(value) <= 2100
        )
        if years >= max(4, int(len(values) * 0.8)):
            return "year"
        return ""

    def _dial_option_plan(self, intent: str, options: list[str]) -> dict[str, Any] | None:
        """Answer a dial-code picker with the applicant's own calling code."""
        try:
            from .utils import dial_code_of, looks_like_dial_option_list

            if not looks_like_dial_option_list(options):
                return None
            personal = dict(self.profile_data.get("personal") or {}) if self.profile_data else {}
            wanted = "".join(
                ch for ch in str(personal.get("phone_country_code") or "") if ch.isdigit()
            )
            if not wanted:
                return None
            for option in options:
                code = "".join(ch for ch in str(dial_code_of(option) or "") if ch.isdigit())
                if code and code == wanted:
                    print(
                        f"      [DIAL-PICKER] ülke kutusu dial kodu listesi; "
                        f"seçilen: {option[:40]}"
                    )
                    return {
                        "status": "planned", "intent": intent,
                        "action": "select_option", "value": option,
                        "confidence": 0.99,
                        "grounding_keys": ["personal.phone_country_code"],
                        "short_reason": "dial-code picker answered with the applicant's code",
                    }
        except Exception:  # noqa: BLE001 - fall back to the country path
            return None
        return None

    def _agent_prepare_field(self, field: DetectedField) -> DetectedField:
        # Oracle/Hermes and several legacy ATSs put our extraction marker on a
        # visual wrapper while the actual native <select> lives just inside it.
        # Rebind ownership before option discovery; otherwise the planner sees
        # options=[] and an LLM is forced to guess a country/instruction.
        prepared = field
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            rebound_native = bool(target.count() and target.evaluate(
                r"""
                node => {
                  if(node.matches?.('input,textarea,select')) return false;
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>2&&r.height>2&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const key=node.getAttribute('data-eaa-field');
                  if(!key) return false;
                  let candidates=[...(node.querySelectorAll?.('select')||[])].filter(visible);
                  if(candidates.length!==1){
                    const root=node.closest?.(
                      'label,fieldset,[role="group"],[class*="question" i],'
                      +'[class*="field" i],[class*="form-group" i],div'
                    );
                    candidates=[...(root?.querySelectorAll?.('select')||[])].filter(visible);
                  }
                  if(candidates.length!==1) return false;
                  node.removeAttribute('data-eaa-field');
                  candidates[0].setAttribute('data-eaa-field',key);
                  return true;
                }
                """
            ))
            if rebound_native:
                prepared = replace(field, kind="select")
                print(f"      [FORM-AGENT] structural rebind: wrapper -> native select ({field.label[:80]})")
        except Exception:
            prepared = field

        # Some ATS libraries expose a visual combobox as an <input type=text>.
        # Promote it structurally before deciding whether options need probing.
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if target.count() and prepared.kind == "text":
                role = normalize_text(str(target.get_attribute("role") or ""))
                popup = normalize_text(str(target.get_attribute("aria-haspopup") or ""))
                controls = str(target.get_attribute("aria-controls") or "").strip()
                expanded = str(target.get_attribute("aria-expanded") or "").casefold()
                if role == "combobox" or popup in {"listbox", "menu"} or controls or expanded in {"true", "false"}:
                    prepared = replace(prepared, kind="combobox")
                    print(f"      [FORM-AGENT] structural promotion: text -> combobox ({field.label[:80]})")
        except Exception:
            prepared = field

        # Micro1-style counters expose their +/- buttons as list/menu items.
        # They are numeric controls, not two answer choices. Rebind the field
        # marker to the editable value inside the same question when needed.
        intent = classify_intent(
            prepared.label, prepared.context_text,
            kind=prepared.kind, options=list(prepared.options or []),
        )
        if intent in {"START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS"}:
            try:
                target = self._scope.locator(f'[data-eaa-field="{prepared.key}"]').first
                rebound = bool(target.count() and target.evaluate(
                    r"""
                    node => {
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                        return r.width>2 && r.height>2 && s.display!=='none' && s.visibility!=='hidden';
                      };
                      const key=node.getAttribute('data-eaa-field');
                      if(!key) return false;
                      if(node.matches('input:not([type="hidden"]),textarea,[contenteditable="true"]')) return true;
                      const root=node.closest(
                        'fieldset,[role="group"],[class*="question" i],[class*="field" i],[class*="form-group" i],div'
                      );
                      const input=[...(root?.querySelectorAll?.(
                        'input:not([type="hidden"]):not([type="button"]):not([type="submit"]),textarea,[contenteditable="true"]'
                      )||[])].find(visible);
                      if(!input) return false;
                      node.removeAttribute('data-eaa-field');
                      input.setAttribute('data-eaa-field',key);
                      return true;
                    }
                    """
                ))
                if rebound:
                    prepared = replace(prepared, kind="number", options=[])
                    print(f"      [FORM-AGENT] structural promotion: stepper -> number ({field.label[:80]})")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_agent_prepare_field")

        if not self._agent_options_need_probe(prepared):
            return prepared
        try:
            options = self._discover_live_options(prepared)
        except Exception:
            options = list(prepared.options or [])
        if options and options != list(prepared.options or []):
            return replace(prepared, options=options)
        return prepared

    def _agent_form_observation(self, fields: list[DetectedField], current: DetectedField) -> dict[str, Any]:
        """Compact full-form context for AI; execution remains one-field-at-a-time."""
        packed=[]
        current_index=0
        for index, raw_field in enumerate(fields[:64]):
            f = current if raw_field.fingerprint == current.fingerprint else raw_field
            if f.fingerprint == current.fingerprint:
                current_index=index
            intent=classify_intent(f.label, f.context_text, kind=f.kind, options=list(f.options or []))
            packed.append({
                "index": index,
                "label": str(f.label or "")[:420],
                "kind": str(f.kind or "")[:32],
                "required": bool(f.required),
                "answered": bool(f.answered),
                "valid": bool(f.valid),
                "value": str(f.value or "")[:220],
                "error": str(f.error or "")[:360],
                "options": [str(x)[:150] for x in list(f.options or [])[:40]],
                "intent_hint": intent,
                "dependency": dependency_hint(f.label, f.context_text),
                "context": str(f.context_text or "")[:500],
            })
        # Link conditional fields to the nearest preceding decision control.
        # The model gets explicit dependency structure instead of having to infer
        # it from prose such as "If Yes" / "If Other" every time.
        for i, row in enumerate(packed):
            if not row.get("dependency"):
                continue
            for j in range(i - 1, -1, -1):
                parent = packed[j]
                if parent.get("kind") in {"select", "combobox", "radio", "checkbox", "checkbox_group"}:
                    row["dependency"] = {**dict(row.get("dependency") or {}),
                                         "parent_index": j,
                                         "parent_label": str(parent.get("label") or "")[:220],
                                         "parent_value": str(parent.get("value") or "")[:120]}
                    break

        return {
            "execution_contract": "ONLY_CURRENT_FIELD_ONE_ACTION_THEN_REOBSERVE",
            "current_index": current_index,
            "current_fingerprint": current.fingerprint,
            "fields_in_dom_order": packed,
            "job": {
                "title": str(self.job.title or "")[:240],
                "company": str(self.job.company or "")[:180],
                "location": str(self.job.location or "")[:180],
                "description": str(self.job.description or "")[:2400],
            },
        }

    def _agent_dependency_state(
        self, fields: list[DetectedField], current: DetectedField
    ) -> tuple[str, DetectedField | None]:
        """Return active/inactive/unknown for simple conditional child fields.

        A conditional child such as ``If Yes...`` must never be answered merely
        because the ATS leaves it visible.  We bind it to the nearest preceding
        structured decision and evaluate that parent's LIVE value.  This makes
        dependencies executable state, not just extra text for the model.
        """
        own = str(current.label or "").strip()
        dep = dependency_hint(own, own if own else str(current.context_text or "")[:500])
        if not dep:
            return "active", None
        try:
            idx = next(
                i for i, item in enumerate(fields)
                if item.fingerprint == current.fingerprint
            )
        except StopIteration:
            return "unknown", None
        parent = None
        for item in reversed(fields[:idx]):
            if item.kind in {"select", "combobox", "radio", "checkbox", "checkbox_group"}:
                parent = item
                break
        if parent is None:
            return "unknown", None
        raw = normalize_text(str(parent.value or ""))
        if not raw or self._looks_like_placeholder(raw):
            return "unknown", parent
        condition = str(dep.get("condition") or "")
        yes_tokens = {"yes", "evet", "ja", "oui", "si", "tak", "ano", "da", "sim", "checked", "true", "1"}
        no_tokens = {"no", "hayir", "nein", "non", "nie", "nee", "nej", "nu", "nao", "false", "0"}
        other_tokens = ("other", "not listed", "andere", "anders", "autre", "otro", "altro", "diger")
        if condition == "OTHER_SELECTED":
            active = any(token in raw for token in other_tokens)
        elif condition == "PARENT_YES":
            active = raw in yes_tokens or raw.startswith("yes ") or raw.startswith("ja ")
        elif condition == "PARENT_NO":
            active = raw in no_tokens or raw.startswith("no ") or raw.startswith("nein ")
        else:
            return "unknown", parent
        return ("active" if active else "inactive"), parent

    def _agent_policy_plan(self, field: DetectedField) -> dict[str, Any] | None:
        # V67: profile/contact identity has an authoritative local source and
        # must NEVER inherit policy intent from neighboring wrapper text.
        # Teamtailor exposed Visa Sponsorship in the same section as First Name
        # and the old policy-first order wrote ``Yes`` into name/email fields.
        if self._semantic_profile_kind(field):
            return None

        # V70: policy decisions for custom selects/radios need the REAL choices.
        # This is especially important for required Gender fields where the only
        # safe automatic action is an explicit "Prefer not to say"-style option.
        # Observe options before deciding policy instead of escalating to manual
        # merely because the extractor saw an unopened combobox.
        policy_field = field
        if field.kind in STRUCTURED_KINDS and not field.options:
            try:
                policy_field = self._agent_prepare_field(field)
            except Exception:
                policy_field = field
        policy_options = list(policy_field.options or [])
        intent=classify_intent(policy_field.label, policy_field.context_text, kind=policy_field.kind, options=policy_options)
        if intent == "UNKNOWN":
            return None
        if intent.startswith("WORK_HISTORY_"):
            # Repeatable history rows are filled only by the CV-grounded
            # collection resolver.  Missing supervisor/phone/salary/type facts
            # are never invented by an LLM or borrowed from another field.
            return {
                "status": "manual_required" if policy_field.required else "planned",
                "intent": intent,
                "action": "manual_required" if policy_field.required else "skip_optional",
                "value": "", "confidence": 1.0, "grounding_keys": [],
                "short_reason": "work-history fact absent from canonical profile",
            }
        if intent.startswith("EDUCATION_HISTORY_"):
            return {
                "status": "manual_required" if policy_field.required else "planned",
                "intent": intent,
                "action": "manual_required" if policy_field.required else "skip_optional",
                "value": "", "confidence": 1.0, "grounding_keys": [],
                "short_reason": "education-row fact absent from canonical profile",
            }
        try:
            policy_question = str(policy_field.label or "")
            if intent == "SALARY_EXPECTATION":
                # Salary period/currency instructions are commonly helper text
                # below the label (Ashby: "annual gross ... and the currency").
                # Include bounded local context only for this domain; other
                # policy fields retain own-label dominance.
                policy_question = f"{policy_question} {str(policy_field.context_text or '')[:900]}".strip()
            plan=plan_from_profile_object(
                intent, options=policy_options,
                profile=self.answer_engine.profile, job=self.job, required=policy_field.required,
                question=policy_question, profile_data=dict(self.profile_data or {}),
                kind=policy_field.kind,
            )
            # A searchable/virtualized combobox exposes only its currently
            # rendered window.  "Turkey is not among these 90 rows" does not
            # prove that Turkey is absent from the full list.  Keep the
            # authoritative profile value and let the executor type/filter it;
            # the live suggestion click + committed-state check remains the
            # acceptance boundary.
            # A "Country" combobox whose LIVE options are dial codes is the
            # left half of a phone widget, not a residence question. The
            # virtual-list branch below deliberately passes options=[] and
            # writes the profile country, which is right for a real country
            # picker and wrong here: Greenhouse took "Türkiye", refused it,
            # and the run stopped every single time. The options were already
            # discovered a few lines above - use them.
            # A calendar's own month/year select is not the question. Writing a
            # semantic answer into it corrupts the widget and leaves the real
            # question unanswered.
            calendar_part = self._is_calendar_part(policy_options)
            if calendar_part:
                today = date.today()
                wanted = (
                    str(today.year) if calendar_part == "year"
                    else today.strftime("%B")
                )
                match = find_option(wanted, policy_options)
                if match:
                    print(
                        f"      [CALENDAR] {policy_field.label[:44]}: takvim "
                        f"{calendar_part} kutusu; bugün seçiliyor ({match})"
                    )
                    return {
                        "status": "planned", "intent": "START_AVAILABILITY",
                        "action": "select_option", "value": match,
                        "confidence": 0.97, "grounding_keys": [],
                        "short_reason": "calendar month/year control set to today",
                    }
                return None
            if (
                plan is None
                and policy_options
                and intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY", "PHONE_COUNTRY_CODE"}
            ):
                dial_plan = self._dial_option_plan(intent, policy_options)
                if dial_plan is not None:
                    plan = dial_plan
            if plan is None and policy_field.kind == "combobox" and intent in {
                "RESIDENCE_COUNTRY", "RESIDENCE_COUNTRY_DETAIL",
                "CITIZENSHIP_COUNTRY", "CITIZENSHIP_COUNTRY_DETAIL",
                "NATIONALITY", "EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME",
                "HIGHEST_EDUCATION", "EDUCATION_DISCIPLINE",
                "REFERRAL_SOURCE",
            }:
                plan = plan_from_profile_object(
                    intent, options=[],
                    profile=self.answer_engine.profile, job=self.job,
                    required=policy_field.required, question=policy_question,
                    profile_data=dict(self.profile_data or {}),
                )
                if plan:
                    plan["short_reason"] = (
                        "profile value routed through searchable virtual list"
                    )
            # A profile value of "Immediately" is semantic availability, not a
            # valid HTML date. Required Date Available controls receive today's
            # date so the same fact can be executed without an AI/provider call.
            date_hint = normalize_text(
                f"{policy_field.label} {policy_field.context_text[:300]}"
            )
            date_shaped = policy_field.kind == "date" or any(token in date_hint for token in (
                "mm/dd/yyyy", "dd/mm/yyyy", "yyyy-mm-dd", "start date",
                "date available", "available date",
            ))
            if plan and intent == "START_AVAILABILITY" and date_shaped:
                value = normalize_text(str(plan.get("value") or ""))
                if value in {"immediately", "immediate", "now", "as soon as possible", "asap"}:
                    plan["action"] = "fill_date" if policy_field.kind == "date" else "fill_text"
                    plan["value"] = date.today().isoformat()
                    plan["short_reason"] = "immediate availability mapped to today's date"
        except Exception:
            return None
        if not plan:
            return None
        action = str(plan.get("action") or "").casefold()
        plan["intent"] = intent
        if action in {"manual_required", "skip_optional"}:
            return plan

        # V108 COVER-LETTER FIREWALL.
        #
        # Observed on a live application: the Cover letter box was submitted
        # containing
        #     "No, I am not currently working at LCKY Group."
        # First a WORK_AUTHORIZATION plan wrote "No" into it, then the
        # free-text rescue decided the box was asking "Already working at LCKY
        # Group?" and overwrote it with that sentence. Either way the applicant
        # would have sent a one-line answer to an unrelated question as their
        # cover letter.
        #
        # A cover-letter box only ever holds cover-letter prose. Any other
        # intent is a mis-binding, so it is refused here and the field is left
        # for the cover-letter path (or a manual stop) instead.
        if self._is_cover_letter_field(policy_field) and intent not in COVER_LETTER_INTENTS:
            print(
                f"      [COVER-LETTER-FIREWALL] {intent or 'UNKNOWN'} reddedildi: "
                f"{policy_field.label[:60]} kapak mektubu alanı"
            )
            return None
        # Never force raw profile text into a native select/radio whose live
        # options could not be observed. Re-observe or escalate instead. This is
        # the exact failure mode that kept typing Türkiye into WIZ legal fields.
        # A CHOOSER IS ANSWERED BY CHOOSING, NOT BY TYPING.
        #
        # "Would you consider relocating for this role?" is a combobox and the
        # policy answered it `fill_text: Yes`. Nothing opened the control, so
        # the executor tried to write into it with no options in hand and died
        # on `Dropdown eşleşmedi/seçilemedi: Yes; seçenekler=[]` -- on the last
        # question of an otherwise finished page. The value was right; only the
        # gesture was wrong, so the gesture is corrected rather than the plan
        # thrown away.
        if policy_field.kind == "combobox" and action == "fill_text":
            plan = dict(plan)
            plan["action"] = "select_option"
            action = "select_option"
        if policy_field.kind in {"select", "radio"} and action != "select_option":
            return None
        value=str(plan.get("value") or "").strip()
        if not value or not semantic_compatible(intent, value, policy_options if action=="select_option" else []):
            return None
        # A YES/NO CONTROL CANNOT HOLD A COUNTRY, WHATEVER ITS LABEL SAYS.
        #
        # Workday's Application Questions opens with "Do you currently have the
        # right/entitlement to work in the COUNTRY where the job is located?".
        # The word country carried the classification, the policy answered
        # "Türkiye" with 0.96 confidence, and the executor died on
        # `Dropdown eşleşmedi/seçilemedi: Türkiye; seçenekler=['Select One',
        # 'Yes', 'No']` -- three retries and the whole AI budget spent on a
        # required question whose answer is one word.
        #
        # The options are read from the live cache as well as the field,
        # because a combobox reports none until it has been opened and the
        # shape is the only thing that can overrule a label.
        if self._plan_value_cannot_fit_the_control(policy_field, policy_options, value):
            obs.event(
                "policy.refused_wrong_shape", level="WARNING",
                intent=str(intent)[:40], value=value[:40],
                label=str(policy_field.label or "")[:120],
                dom_id=str(getattr(policy_field, "dom_id", "") or "")[:80],
                kind=str(policy_field.kind or "")[:20],
                options=[str(x)[:30] for x in (policy_options or [])][:8],
                context=str(getattr(policy_field, "context_text", "") or "")[:160],
            )
            return None
        return plan

    def _plan_value_cannot_fit_the_control(
        self, field: DetectedField, options: list[str], value: str
    ) -> bool:
        """Is this a boolean control being handed something that is not one?"""
        if field.kind not in {"select", "combobox", "radio"}:
            return False
        live = [str(x) for x in (options or [])]
        if not live:
            try:
                cached = (
                    self._agent_live_option_cache.get(
                        f"{field.fingerprint}:{normalize_text(field.value)}"
                    )
                    or self._agent_live_option_cache.get(
                        self._agent_option_semantic_key(field)
                    )
                )
                live = [str(x) for x in (cached or [])]
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_plan_value_cannot_fit_the_control")
                return False
        if not live:
            return False
        try:
            from .ai.form_agent_v2 import _options_are_boolean
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_plan_value_cannot_fit_the_control")
            return False
        if not _options_are_boolean(live):
            return False
        answer = normalize_text(value)
        return answer not in {
            "yes", "no", "ja", "nein", "nee", "oui", "non", "si", "sim", "nao",
            "evet", "hayir", "true", "false",
        }

    @staticmethod
    def _agent_plan_answer(plan: dict[str, Any] | None, field: DetectedField) -> str | None:
        if not isinstance(plan, dict):
            return None
        action=str(plan.get("action") or "").strip().casefold()
        if action not in {"select_option", "fill_text", "fill_number", "fill_date", "check", "uncheck"}:
            return None
        value=str(plan.get("value") or "").strip()
        if action == "check" and not value:
            value="Yes"
        elif action == "uncheck" and not value:
            value="No"
        intent=str(plan.get("intent") or classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or [])))
        # V74 CUSTOM AUTOCOMPLETE BRIDGE. Some ATSs expose searchable dropdowns
        # as plain text inputs with no ARIA metadata until they are focused.
        # Policy still owns a bounded option (for example LinkedIn), and the
        # text filler commits a real popup suggestion afterwards. Treating this
        # as an arbitrary select->text coercion would be unsafe, so allow only
        # the small set of explicitly searchable semantic domains.
        searchable_intents = {
            "REFERRAL_SOURCE", "AREA_OF_INTEREST", "PREFERRED_LOCATION",
            "CURRENT_LOCATION", "LOCATION", "RESIDENCE_COUNTRY",
            "RESIDENCE_COUNTRY_DETAIL", "CITIZENSHIP_COUNTRY",
            "CITIZENSHIP_COUNTRY_DETAIL", "NATIONALITY",
            "EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME",
            "HIGHEST_EDUCATION", "EDUCATION_DISCIPLINE",
        }
        compatible_action = (
            "fill_text"
            if field.kind == "text" and action == "select_option" and intent in searchable_intents
            else action
        )
        if not action_compatible(field.kind, compatible_action, list(field.options or [])):
            return None

        # Salary plans keep a numeric execution value for genuine number inputs
        # and a currency-qualified presentation for text inputs whose prompt
        # explicitly requests the currency.
        if (
            intent == "SALARY_EXPECTATION"
            and field.kind in {"text", "textarea"}
            and bool(plan.get("currency_requested"))
            and str(plan.get("formatted_value") or "").strip()
        ):
            value = str(plan.get("formatted_value") or "").strip()
        options=list(field.options or []) if action == "select_option" else []
        if not semantic_compatible(intent, value, options):
            return None

        # V112 A YES/NO IS NOT AN ANSWER TO "PLEASE SPECIFY".
        #
        # Observed live: "This role will be based in either our Waterford or
        # Dublin based office ... Please specify the location you are based
        # closest to and if you are able to commute on a 3 day per week basis"
        # classifies as COMMUTABLE_DISTANCE, so the free-text box received
        # "No". The autocomplete recovery then retyped it as "Nej" and "Nie".
        # A compound question that asks the applicant to NAME something needs
        # prose; refusing here hands it to the model instead of sending a bare
        # negative to an employer.
        if (
            is_boolean_intent(intent)
            and field.kind in {"text", "textarea"}
            and not field.options
            and len(normalize_text(value).split()) <= 2
        ):
            prompt = normalize_text(f"{field.label} {field.context_text[:200]}")
            if any(token in prompt for token in (
                "specify", "please state", "please indicate", "describe",
                "tell us", "let us know which", "which office", "which location",
                "bitte geben sie an", "bitte nennen", "veuillez preciser",
                "precisez", "indique", "especifique", "specificare",
                "belirtiniz", "belirtin", "vermeld",
            )):
                print(
                    f"      [SHAPE-GUARD] {field.label[:44]}: serbest metin "
                    f"sorusu evet/hayir ile cevaplanmayacak ({value[:20]})"
                )
                obs.event(
                    "field.shape_rejected", level="WARNING",
                    field=field.key, label=field.label, kind=field.kind,
                    intent=intent, value=value,
                    reason="boolean_into_specify_prompt",
                )
                return None

        # V111 A CALENDAR DATE ONLY GOES INTO A DATE FIELD.
        #
        # Last gate before a planned value is written. On a leaked ATS import
        # block the section context turned eleven unrelated optional fields
        # into START_AVAILABILITY, and today's date was written into `source`,
        # `system id`, `status`, `bin` and - worst - `IBAN`. The classifier
        # fixes above stop the known wordings; this stops the SHAPE, whatever
        # future label or provider produces it.
        #
        # A field is date-capable when the control itself is a date control, or
        # when its own label/prompt asks for one. Everything else refuses the
        # value and lets the field fall through unanswered, which is the cheap
        # failure: one extra prompt instead of a wrong fact sent to an employer.
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            date_prompt = normalize_text(f"{field.label} {field.context_text[:200]}")
            date_capable = (
                field.kind in {"date", "month", "week", "datetime-local"}
                or any(token in date_prompt for token in (
                    "date", "tarih", "datum", "fecha", "data", "dato", "paiva",
                    "when can you start", "available", "availability",
                    "mm/dd/yyyy", "dd/mm/yyyy", "yyyy-mm-dd",
                ))
            )
            if not date_capable:
                print(
                    f"      [SHAPE-GUARD] {field.label[:44]}: tarih değeri "
                    f"tarih alanı olmayan kutuya yazılmayacak ({value})"
                )
                obs.event(
                    "field.shape_rejected", level="WARNING",
                    field=field.key, label=field.label, kind=field.kind,
                    intent=intent, value=value, reason="date_into_non_date_field",
                )
                return None
        return value

    def _should_correct_prefilled(self, field: DetectedField) -> bool:
        """Correct ATS defaults that conflict with authoritative profile facts.

        Sonuç alan+değer başına önbelleklenir.  Bu kontrol ``pending`` liste
        kavrayışı içinde her iterasyonda, cevaplanmış HER alan için
        çalışıyordu ve her çağrı answer-engine + DB sorgusu tetikliyordu:
        30 alanlı bir formda ~600 gereksiz sorgu.  Karar aynı değer için
        değişmediğinden önbellek güvenli.
        """
        cache_key = f"{field.fingerprint}|{normalize_text(str(field.value or ''))}"
        cached = self._prefill_decisions.get(cache_key)
        if cached is not None:
            return cached
        decision = self._should_correct_prefilled_uncached(field)
        self._prefill_decisions[cache_key] = decision
        return decision

    def _should_correct_prefilled_uncached(self, field: DetectedField) -> bool:
        if not field.answered or field.kind in {"file", "password", "checkbox_group"}:
            return False
        # Counters and salary inputs often ship with arbitrary UI defaults
        # (Micro1 showed 3 start-days, 1 hour/week and USD 1/hour). A non-empty
        # default is not applicant evidence. Correct only stable profile/policy
        # domains; ordinary user-entered fields remain untouched.
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        if intent in {
            "START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS", "SALARY_EXPECTATION",
            "APPLICATION_PRIVACY_CONSENT", "FUTURE_OPPORTUNITIES_CONSENT",
            "MARKETING_CONSENT",
            # LEGAL STATEMENTS ARE NEVER INHERITED. Workday keeps a draft
            # server-side, so a wrong answer from an earlier session comes back
            # already selected: "Have you previously worked at Flex?" was
            # answered Yes by a model in one run and arrived pre-selected in
            # the next, where `answered=true` meant nothing re-examined it.
            # These four say something about the applicant to an employer, so
            # a value that contradicts the policy is corrected, not inherited.
            "WORK_AUTHORIZATION", "VISA_SPONSORSHIP",
            "FORMER_EMPLOYEE", "FORMER_EMPLOYEE_DETAIL",
            "CURRENT_TARGET_EMPLOYEE",
        }:
            try:
                plan = plan_from_profile_object(
                    intent,
                    options=list(field.options or []),
                    profile=self.answer_engine.profile,
                    job=self.job,
                    required=field.required,
                    question=f"{field.label} {str(field.context_text or '')[:500]}",
                    profile_data=dict(self.profile_data or {}),
                )
                expected = str((plan or {}).get("value") or "").strip()
                if expected:
                    return not self._value_matches_expected(field, str(field.value or ""), expected)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_should_correct_prefilled_uncached")
        label = normalize_text(f"{field.label} {field.context_text[:240]}")
        authoritative = (
            "citizenship", "nationality", "country", "country of residence",
            "country region", "city", "town", "state", "province", "region",
            "linkedin", "website", "portfolio",
        )
        if not any(marker in label for marker in authoritative):
            return False
        try:
            expected = self._answer_for_field(field, allow_prompt=False)
        except Exception:
            return False
        if expected is None or not str(expected).strip():
            return False

        current = str(field.value or "").strip()
        if field.options:
            expected_option = find_option(str(expected), field.options)
            current_option = find_option(current, field.options)
            if expected_option is not None:
                return normalize_text(current_option or current) != normalize_text(expected_option)

        if any(marker in label for marker in ("country", "citizenship", "nationality")):
            from .utils import canonical_country_option
            expected_country = canonical_country_option(str(expected))
            current_country = canonical_country_option(current)
            if expected_country:
                return current_country != expected_country

        return normalize_text(current) != normalize_text(str(expected))

    @staticmethod
    def _is_phone_dial_field(field: DetectedField) -> bool:
        """Recognise the country/+dial-code half of a composite phone widget.

        Custom ATS controls often expose ``Code*`` as a combobox with zero
        options until opened.  Structural label/context evidence therefore
        precedes the old large-option-list heuristic.

        V102: the dial half is NOT always a select. Skeeled renders it as a
        numeric input with a spinner and a dropdown arrow, so the old
        select/combobox gate rejected it, the control was treated as an
        ordinary field, and the SUBSCRIBER NUMBER was typed into the country
        code box:

            Code*         + 5301234566      <- wrong, expects 90
            Phone number*   05301234566

        Text-like kinds are therefore admitted, but only through the strict
        "explicit code label + phone context" path below; the looser
        zero-option and long-option-list heuristics stay select/combobox only.
        """
        text_like = field.kind in {"text", "number", "tel"}
        if field.kind not in {"select", "combobox"} and not text_like:
            return False

        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:500])
        hint = normalize_text(f"{field.label} {field.context_text[:500]}")
        explicit_code = label in {
            "code", "phone code", "country code", "dial code", "calling code",
            "prefix", "phone prefix", "telefon code", "telefonvorwahl",
            "landervorwahl", "laendervorwahl",
        }
        phone_context = any(token in context for token in (
            "phone number", "phone", "mobile", "telephone", "telefonnummer",
            "telefono", "teléfono", "numero de telefono",
        ))
        if explicit_code and phone_context:
            return True
        if text_like:
            # Everything below relies on option lists, which a text input does
            # not have. Without the explicit label above it is not a dial box.
            return False
        # Oracle HCM/Redwood often exposes the left half of the composite phone
        # widget as a zero-option combobox whose extracted label is merely
        # "Phone Number" while the visible placeholder says "Country code".
        # Context evidence is sufficient here because the control is already a
        # select/combobox.
        if (
            any(token in hint for token in ("country code", "dial code", "calling code", "phone code"))
            and any(token in hint for token in ("phone", "telephone", "mobile"))
        ):
            return True

        options = [str(x or "") for x in (field.options or [])]
        if len(options) < 8:
            return False
        dial_count = sum(
            1 for value in options if re.search(r"\+\s*\d{1,4}\b", value)
        )
        if dial_count < min(8, max(4, len(options) // 6)):
            return False
        return (
            any(token in hint for token in (
                "phone", "mobile", "telephone", "telefon", "telefono", "teléfono",
                "dial", "calling code", "country code", "prefix"
            ))
            or dial_count >= 20
        )

    def _is_phone_dial_field_runtime(self, field: DetectedField) -> bool:
        """Static semantics + local DOM adjacency for ambiguous ``Code`` fields."""
        if self._is_phone_dial_field(field):
            return True
        # V102: a text/number "Code" box is still a dial control when the DOM
        # below proves a separate subscriber input in the same phone widget.
        if field.kind not in {"select", "combobox", "text", "number", "tel"}:
            return False
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:520])
        explicit_labels = {
            "code", "prefix", "dial", "dial code", "phone code",
            "country code", "calling code", "telefonvorwahl",
            "landervorwahl", "laendervorwahl",
        }
        if label not in explicit_labels:
            oracle_like = (
                label in {"phone", "phone number", "telephone", "mobile"}
                and (field.kind in {"select", "combobox"} or any(token in context for token in (
                    "country code", "dial code", "calling code", "phone code"
                )))
            )
            # Some phone libraries expose the flag/calling-code surrogate as a
            # plain ``Country`` combobox.  Treat that ambiguous label as a dial
            # field ONLY when local DOM adjacency below proves that a distinct
            # subscriber-number input lives in the same phone widget.
            # V111. Requiring "phone" in the extracted CONTEXT was too strict:
            # Greenhouse puts the flag/dial picker and the number input in
            # SEPARATE containers, so the picker's context never mentions the
            # phone. The field was therefore treated as a residence country,
            # answered with fill_text "Türkiye", and the widget pushed "90"
            # into the number box - destroying a phone number that had already
            # been filled correctly one step earlier.
            #
            # The DOM adjacency test below is the reliable gate anyway: it
            # requires a distinct subscriber input inside the same phone widget.
            # Let that decide instead of the surrounding prose.
            ambiguous_phone_country = label in {
                "country", "country region", "country/region", "phone country",
                "country code", "phone country code",
            }
            if not oracle_like and not ambiguous_phone_country:
                return False
        # An option list made of dial codes settles it without touching the DOM.
        # A residence-country picker lists country names, never "+90" rows.
        try:
            from .utils import looks_like_dial_option_list

            if looks_like_dial_option_list(list(field.options or [])):
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_is_phone_dial_field_runtime")
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            # A label that literally says "code"/"prefix"/"dial" is already
            # explicit about being the dial half. Such a control only needs a
            # phone peer somewhere near it: the strict container rule below
            # exists to protect the ambiguous plain "Country" case, and
            # applying it to these would reject genuine dial boxes.
            explicit_code = any(
                token in label for token in ("code", "prefix", "dial", "vorwahl")
            ) and not any(
                # A post code sits next to the phone box on most address forms
                # and would otherwise be handed "+90".
                token in label for token in (
                    "postal", "post code", "postcode", "zip", "eircode",
                    "plz", "posta kodu", "codice postale", "codigo postal",
                )
            )
            return bool(target.evaluate(
                r"""
                (node, explicitCode) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                  const TEL='input[type="tel"],input[name*="phone" i],input[id*="phone" i],'
                    +'input[name*="mobile" i],input[id*="mobile" i]';
                  if(explicitCode){
                    let node2=node;
                    for(let d=0; node2 && d<6; d++, node2=node2.parentElement){
                      const t=clean(node2.innerText||node2.textContent||'');
                      if(!/phone|mobile|telephone|telefon|tel[eé]fono/.test(t)) continue;
                      if([...node2.querySelectorAll(TEL)].some(el=>el!==node)) return true;
                    }
                  }
                  // Never treat a page/form/section wrapper as "the phone
                  // widget": every country question on the page would then
                  // look like a dial control.
                  const WRAP=new Set(['FORM','FIELDSET','BODY','HTML','MAIN','SECTION','ARTICLE']);
                  // Geometry settles the cases the DOM tree cannot. Greenhouse
                  // puts the dial half and the subscriber box in unrelated
                  // branches, but they are drawn as one row: same vertical
                  // band, a few pixels apart. A residence-country or city
                  // question always sits on its own line.
                  const adjacentPhone=()=>{
                    let shell=node, r=node.getBoundingClientRect();
                    for(let d=0; d<5 && shell.parentElement; d++){
                      shell=shell.parentElement;
                      const s=shell.getBoundingClientRect();
                      if(s.width>=60 && s.height>=20 && s.height<=140){ r=s; break; }
                    }
                    if(!r.width || !r.height) return false;
                    const mid=r.top+r.height/2;
                    for(const el of document.querySelectorAll(TEL)){
                      if(el===node) continue;
                      const b=el.getBoundingClientRect();
                      if(!b.width || !b.height) continue;
                      // Same row: the phone box straddles this control's centre.
                      if(mid < b.top-4 || mid > b.bottom+4) continue;
                      const gapRight=b.left-r.right, gapLeft=r.left-b.right;
                      if(gapRight>=-6 && gapRight<=80) return true;
                      if(gapLeft>=-6 && gapLeft<=80) return true;
                    }
                    return false;
                  };
                  // The SUBSCRIBER input is never the dial half of its own
                  // widget. Identify it by name, not by type: plenty of real
                  // dial controls are also rendered as input[type=tel].
                  try{
                    if(node.matches('input[type="tel"]')){
                      const self=clean((node.getAttribute('name')||'')+' '
                        +(node.id||'')+' '+(node.getAttribute('aria-label')||''));
                      if(/phone|mobile|telefon/.test(self)
                         && !/code|prefix|dial|country|region/.test(self)) return false;
                    }
                  }catch(e){}
                  try{ if(adjacentPhone()) return true; }catch(e){}
                  let cur=node;
                  for(let depth=0; cur && depth<5; depth++,cur=cur.parentElement){
                    if(WRAP.has(cur.tagName)) break;
                    const own=clean(cur.innerText||cur.textContent||'');
                    // Greenhouse renders the dial half as a react-select whose
                    // subscriber input is in a different branch entirely, so no
                    // walk from here can find it. What it does show is its own
                    // value: "+90". A residence-country control shows a country
                    // name, never a dial code, so this is decisive on its own.
                    if(/^\+\s?\d{1,4}$/.test(own)) return true;
                    // Flag/country switchers name themselves, and only phone
                    // widgets have one.
                    const switcher=[...cur.querySelectorAll('button,[role="button"]')].some(el=>{
                      const t=clean(el.getAttribute('aria-label')||el.getAttribute('title')||'');
                      return /change country|select country|country code|calling code/.test(t)
                        || /selected .*\(\+\d/.test(t);
                    });
                    if(switcher) return true;
                    const peers=[...cur.querySelectorAll(TEL)].filter(el=>el!==node);
                    if(!peers.length) continue;
                    // A composite phone widget is a TIGHT row: the country half
                    // plus the subscriber input. A residence-country question
                    // sits in its own block alongside many other controls.
                    const controls=[...cur.querySelectorAll('input,select,textarea')]
                      .filter(el=>clean(el.getAttribute('type'))!=='hidden');
                    if(controls.length>3) continue;
                    if(/phone|mobile|telephone|telefon|tel[eé]fono|numero de telefono/.test(own))
                      return true;
                  }
                  return false;
                }
                """,
                explicit_code,
            ))
        except Exception:
            return False

    @staticmethod
    def _turkey_dial_option(options: list[str]) -> str | None:
        """Return the exact visible +90 option from a dial-code list."""
        candidates = [str(x or "").strip() for x in (options or []) if str(x or "").strip()]
        for value in candidates:
            norm = normalize_text(value)
            if re.search(r"\+\s*90\b", value) and any(
                token in norm for token in ("turkey", "turkiye", "turquia")
            ):
                return value
        for value in candidates:
            if re.search(r"\+\s*90\b", value):
                return value
        return None

    @staticmethod
    def _phone_digits(value: str) -> str:
        return re.sub(r"\D", "", str(value or ""))

    @staticmethod
    def _phone_value_matches_expected(
        current: str,
        expected: str,
        *,
        allow_local: bool,
    ) -> bool:
        """Country-aware phone comparison.

        The old verifier compared only the last 10 digits.  That made an
        explicitly wrong international value such as ``+53 7...`` look equal
        to the desired Turkish ``+90 537...`` because both ended with the same
        subscriber digits. Ambiguous local numbers require a separate verified
        Türkiye/+90 selector; an explicit Turkish domestic 0 + 10-digit
        subscriber format is also accepted when it matches the profile number.
        """
        raw_current = str(current or "").strip()
        raw_expected = str(expected or "").strip()
        have = re.sub(r"\D", "", raw_current)
        want = re.sub(r"\D", "", raw_expected)
        if not have or not want:
            return False

        # "0090 537..." is the same international claim as "+90 537...".
        # Only the prefix spelling differs, so remember that it WAS one:
        # without this the value fell through to the domestic branch, hit the
        # ">= 12 digits" guard and a correctly filled field was reported as
        # unverified.
        current_is_international = raw_current.lstrip().startswith("+")
        if have.startswith("00"):
            have = have[2:]
            current_is_international = True
        if want.startswith("00"):
            want = want[2:]

        if have == want:
            return True

        # Any explicit international value ('+90...' or '0090...') is a country
        # claim.  A +53/+31/etc. value must never pass by subscriber-tail
        # coincidence.
        if current_is_international:
            # Some composite widgets keep +90 in the country control but also
            # normalize the subscriber input to a full +90... E.164 value.
            # Accept that exact Turkish international representation when the
            # profile stores the same number in national form.
            local_want = want[2:] if len(want) >= 12 and want.startswith("90") else want
            if have.startswith("90") and len(local_want) == 10:
                return have[2:] == local_want
            return False

        # A full digits-only international value must also match exactly.
        if len(have) >= 12:
            return False

        # National Turkish forms may be 537... or 0537... only when +90/Turkey
        # is verified in the sibling selector.  A leading-zero 11-digit value
        # is already an explicit Turkish domestic representation and can be
        # accepted without a separate selector when its subscriber digits match.
        local_have = have[1:] if len(have) == 11 and have.startswith("0") else have
        local_want = want[2:] if len(want) >= 12 and want.startswith("90") else want
        if len(local_have) != 10 or len(local_want) != 10:
            return False
        explicit_turkish_domestic = len(have) == 11 and have.startswith("0")
        if not allow_local and not explicit_turkish_domestic:
            return False
        return local_have == local_want

    def _phone_country_verified_near_target(self, target: Locator) -> bool:
        """Verify the ACTUAL selected phone country next to one tel input.

        Never trusts an earlier click attempt or cache flag.  It inspects live
        select/button/combobox/data attributes around the phone control and
        requires Turkey/Türkiye/TR/+90 evidence on the selected country widget.
        """
        try:
            return bool(target.evaluate(
                r"""
                node => {
                  if(!node) return false;
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const turkey=v=>{
                    const t=norm(v);
                    return /(^|\b)(turkey|turkiye|turquia|turkei|turquie|turchia)(\b|$)/.test(t)
                      || /(^|[^a-z])tr([^a-z]|$)/.test(t);
                  };
                  const dial90=v=>/(^|\D)\+?\s*90(\D|$)/.test(clean(v));
                  const selectedEvidence=el=>{
                    if(!el || el===node) return false;
                    if(el.matches?.('select')){
                      const selected=el.options?.[el.selectedIndex];
                      return !!selected && (turkey(selected.text) || dial90(selected.text));
                    }
                    if(el.querySelector?.('select,[role="listbox"]')) return false;
                    const attrs=[
                      el.innerText, el.textContent, el.value,
                      el.getAttribute?.('aria-label'), el.getAttribute?.('title'),
                      el.getAttribute?.('data-country'),
                      el.getAttribute?.('data-country-code'),
                      el.getAttribute?.('data-dial-code'),
                      el.getAttribute?.('data-phone-code')
                    ].filter(Boolean).join(' ');
                    return turkey(attrs) || dial90(attrs);
                  };

                  let current=node.parentElement;
                  for(let depth=0; current && depth<6; depth++,current=current.parentElement){
                    for(const sel of current.querySelectorAll?.('select')||[]){
                      const opt=sel.options?.[sel.selectedIndex];
                      if(opt && selectedEvidence(opt)) return true;
                      if(selectedEvidence(sel)) return true;
                    }
                    const controls=current.querySelectorAll?.(
                      'button,[role="button"],[role="combobox"],'
                      +'[aria-haspopup="listbox"],[class*="country" i],'
                      +'[class*="dial" i],[class*="flag" i],'
                      +'[data-country],[data-country-code],[data-dial-code]'
                    )||[];
                    for(const el of controls){
                      if(selectedEvidence(el)) return true;
                    }
                    const hidden=current.querySelectorAll?.(
                      'input[type="hidden"][name*="country" i],'
                      +'input[type="hidden"][name*="dial" i],'
                      +'input[type="hidden"][name*="phone" i]'
                    )||[];
                    for(const el of hidden){
                      if(selectedEvidence(el)) return true;
                    }
                  }
                  return false;
                }
                """
            ))
        except Exception:
            return False

    def _any_verified_turkey_phone_country(self) -> bool:
        """Return True only when a live phone widget visibly stores Türkiye/+90."""
        scopes = [self.page, *[
            frame for frame in self.page.frames
            if frame is not self.page.main_frame
        ]]
        for scope in scopes:
            try:
                tels = scope.locator(
                    'input[type="tel"], input[autocomplete="tel"], '
                    'input[autocomplete="tel-national"], input[name*="phone" i], '
                    'input[id*="phone" i], input[name*="mobile" i], input[id*="mobile" i]'
                )
                for i in range(min(tels.count(), 8)):
                    tel = tels.nth(i)
                    if tel.is_visible(timeout=100) and self._phone_country_verified_near_target(tel):
                        return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_any_verified_turkey_phone_country")

            # Oracle HCM can render the number as a plain text input. Verify the
            # visible Country-code control directly rather than requiring a TEL
            # neighbour.
            try:
                if bool(scope.evaluate(r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';};
                      const good=v=>{const raw=clean(v),t=norm(raw);return /\+?\s*90\b/.test(raw)||/(turkey|turkiye|turquia)/.test(t);};
                      for(const el of [...document.querySelectorAll('select,[role="combobox"],[aria-haspopup="listbox"],button,input,[data-country-code],[data-dial-code]')].filter(visible)){
                        const own=norm([el.getAttribute?.('aria-label'),el.getAttribute?.('placeholder'),el.getAttribute?.('title'),el.name,el.id].filter(Boolean).join(' '));
                        let wrap=''; let cur=el;
                        for(let d=0;cur&&d<5;d++,cur=cur.parentElement){const t=norm(cur.innerText||cur.textContent||'');if(/phone number|telephone|mobile/.test(t)){wrap=t;break;}}
                        if(!(/country code|dial code|calling code|phone code/.test(own)||(/country code|dial code|calling code|phone code/.test(wrap)&&/phone number|telephone|mobile/.test(wrap)))) continue;
                        if(String(el.tagName||'').toLowerCase()==='select'){const opt=el.options?.[el.selectedIndex];if(opt&&good(opt.text))return true;continue;}
                        const evidence=[el.innerText,el.textContent,el.value,el.getAttribute?.('aria-valuetext'),el.getAttribute?.('data-value'),el.getAttribute?.('data-country-code'),el.getAttribute?.('data-dial-code')].filter(Boolean).join(' ');
                        if(good(evidence)) return true;
                      }
                      return false;
                    }
                """)):
                    return True
            except Exception:
                continue
        return False

    #: The parts of a composite phone widget, and the words each answers to.
    #: Only the subscriber number is "phone:number"; every other part is its
    #: own question with its own answer.
    _PHONE_PART_WORDS: dict[str, tuple[str, ...]] = {
        "country": (
            "country phone code", "country code", "phone code", "dial code",
            "calling code", "area code", "phone prefix", "prefix",
            "telefonvorwahl", "landervorwahl", "laendervorwahl", "vorwahl",
            "ulke kodu", "alan kodu", "indicatif", "prefijo", "prefisso",
        ),
        "device_type": (
            "phone device type", "device type", "phone type", "type of phone",
            "telefontyp", "telefon turu", "telefon tipi", "tipo de telefono",
        ),
        "extension": (
            "phone extension", "extension", "durchwahl", "dahili", "poste",
            "extensao", "interno",
        ),
    }

    @staticmethod
    def _phone_part_probe(field: DetectedField) -> str:
        """The words that name this control, id first.

        THE SITE'S OWN ID OUTRANKS A REPAIRED LABEL. Immediately after Apply
        Manually, Workday has not yet drawn the `label[for]` relations, and
        extraction named BOTH `phoneNumber--phoneType` and
        `phoneNumber--countryPhoneCode` "Phone Number" from the section
        heading. Every receipt then landed on the number's operation, so the
        engine believed the applicant's phone number was "Türkiye (+90)" and
        typed it into the box, which Workday answered with "Enter a valid
        format for Phone Number."

        `phoneNumber--countryPhoneCode` is not ambiguous, and neither is any
        other author's id: camel case and separators are just word breaks.
        """
        machine = " ".join(
            str(getattr(field, name, "") or "")
            for name in ("dom_id", "name", "automation_id")
        )
        machine = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", machine)
        machine = re.sub(r"[_\-.:\[\]]+", " ", machine)
        return normalize_text(machine)

    def _phone_part_role(self, field: DetectedField) -> str:
        """Which HALF of a phone widget this control is.

        A PHONE WIDGET IS SEVERAL QUESTIONS, NOT ONE. Every control whose label
        contains "phone" used to share the single operation key
        `phone:number`, so on Workday -- which renders Phone Device Type,
        Country Phone Code, Phone Number and Phone Extension as four separate
        required controls -- one receipt satisfied all four. The country code
        was committed as `Türkiye (+90)` and the engine then believed the
        SUBSCRIBER NUMBER had been answered with a country name, looked for
        5301234566 among that control's options, and stopped the run.

        A bare "Phone" or "Mobile" is still the number, which is what every
        single-input form asks for.
        """
        label_hint = normalize_text(
            f"{field.label} {getattr(field, 'placeholder', '') or ''}"
        )
        # The id is asked first and, when it names a part, it decides.
        for hint in (self._phone_part_probe(field), label_hint):
            if not hint:
                continue
            best_role, best_len = "number", 0
            for role, words in self._PHONE_PART_WORDS.items():
                for word in words:
                    if word in hint and len(word) > best_len:
                        best_role, best_len = role, len(word)
            if best_role != "number":
                return best_role
        return "number"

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
        if field.kind == "tel" or any(token in own_hint for token in (
            "phone", "mobile", "telephone", "telefon", "telefono", "teléfono"
        )):
            return f"phone:{self._phone_part_role(field)}"
        # fingerprint is now deliberately rerender-stable.  The old
        # operation key mixed in context_text/options, both of which mutate
        # after validation and virtual-list hydration. That made the same
        # Country/Source field look like a brand-new operation forever.
        if str(field.fingerprint or "").strip():
            return f"field:{field.fingerprint}"
        return stable_hash(normalize_text(field.label)[:160], str(field.kind or ""))

    @staticmethod
    def _file_error_is_blocking(field: DetectedField) -> bool:
        error = normalize_text(str(field.error or ""))
        return bool(error) and any(token in error for token in (
            "required", "upload", "file", "resume", "cv", "attachment",
            "unsupported", "invalid type", "file type", "too large", "size",
            "document", "dosya", "belge",
        ))

    def _file_receipt_accepted(
        self,
        field: DetectedField,
        expected: str | Path | None = None,
    ) -> bool:
        if field.kind != "file":
            return False
        slot = self._file_slot(field)
        receipt = self._file_upload_receipts.get(slot)
        if not receipt:
            return False
        if self._file_error_is_blocking(field):
            self._file_upload_receipts.pop(slot, None)
            return False
        # A session receipt is never allowed to overrule live server/UI
        # validation. Custom uploaders may clear/reset the native input and
        # leave a visible "Resume is required" message after a failed upload.
        if slot == "resume" and self._resume_required_error_visible():
            self._file_upload_receipts.pop(slot, None)
            return False
        if slot == "resume":
            # A slot-level receipt cannot prove that THIS required upload control
            # is populated.  RecruitCRM/BambooHR can expose multiple Resume-like
            # controls; one successful upload previously suppressed another blank
            # "Job Application Resume" field.  Trust the receipt only when this
            # field has live filename evidence or the page does not explicitly say
            # that its chooser is empty.
            try:
                if bool(self._scope.evaluate(r"""
                    ({key}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const node=document.querySelector(`[data-eaa-field="${CSS.escape(key)}"]`);
                      if(!node) return false;
                      let cur=node;
                      for(let d=0;cur&&d<5;d++,cur=cur.parentElement){
                        const t=clean(cur.innerText||cur.textContent||'');
                        if(/no file selected|no file chosen|choose file\*?|resume is required|cv is required/.test(t)) return true;
                      }
                      return false;
                    }
                """, {"key": field.key})):
                    return False
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_file_receipt_accepted")
        if expected:
            expected_name = Path(str(expected)).name.casefold()
            if expected_name and receipt.casefold() != expected_name:
                return False
        return True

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

    def _record_successful_operation(self, field: DetectedField, answer: str) -> None:
        obs.event(
            "field.filled",
            field=str(field.key or ""),
            kind=str(field.kind or ""),
            label=str(field.label or "")[:160],
            required=bool(field.required),
            answer=str(answer)[:200],
            option_count=len(field.options or []),
        )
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
                self._reassert_damaged_answers(key)
            except Exception as _obs_exc:  # noqa: BLE001 - never break a fill
                obs.swallowed(_obs_exc, "reassert_damaged_answers")
        if field.kind == "file":
            self._file_upload_receipts[self._file_slot(field)] = Path(str(answer)).name

    #: Controls a value can be forced back into without opening a widget.
    _TEXT_LIKE_KINDS = {"text", "email", "tel", "url", "number", "textarea", "date"}

    def _reassert_damaged_answers(self, current_key: str) -> int:
        """Undo collateral damage a write did to an already-correct field.

        The phone guard was this idea applied to one widget: choosing a country
        rewrote the subscriber box and the number was lost. The same shape
        happens elsewhere - a country answer leaking into "Current Location",
        an option click resetting a neighbour - and the engine only found out
        much later, if at all.

        The rule is narrow on purpose: a field is only repaired when WE wrote
        it, it was accepted, and its live value no longer matches what we
        wrote. A field nobody has answered yet is never touched, and neither is
        the field currently being worked on.
        """
        completed = getattr(self, "_completed_operations", None)
        if not completed:
            return 0
        try:
            fields = self.extract_fields()
        except Exception:  # noqa: BLE001 - repair is best-effort
            return 0

        restored = 0
        for field in fields:
            key = self._operation_key(field)
            if key == current_key:
                continue
            expected = completed.get(key)
            if not expected:
                continue
            live = str(getattr(field, "value", "") or "")
            if field.valid and not field.error and self._value_matches_expected(field, live, str(expected)):
                continue

            kind = str(field.kind or "").casefold()
            # A file input never reports what we uploaded: the browser
            # exposes a basename, or nothing at all. Re-uploading the CV
            # because of that produced the observed endless
            #   [ANSWER-GUARD] CV or resume: deger bozulmustu (...)
            # loop. Uploads are tracked by _file_upload_receipts, which
            # is the path that actually knows a slot is filled.
            if kind == "file":
                continue
            if self._answer_guard_repairs.get(key, 0) >= 1:
                continue
            self._answer_guard_repairs[key] = self._answer_guard_repairs.get(key, 0) + 1
            if kind in self._TEXT_LIKE_KINDS:
                # A text box can be written back deterministically.
                if self._force_text_value(field, str(expected)):
                    restored += 1
                    print(
                        f"      [ANSWER-GUARD] {field.label[:46]}: değer bozulmuştu "
                        f"({live[:24]!r}); geri yazıldı"
                    )
                    continue
            # A select/radio/combobox cannot be forced safely. Drop the receipt
            # so the ordered pass answers it again through its own widget path.
            completed.pop(key, None)
            self._deferred_operations.discard(key)
            print(
                f"      [ANSWER-GUARD] {field.label[:46]}: değer bozulmuştu "
                f"({live[:24]!r}); yeniden cevaplanacak"
            )
            restored += 1
        return restored

    def _force_text_value(self, field: DetectedField, value: str) -> bool:
        """Restore through browser input events, then check the site's state."""
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            # Clear first: fill(same_value) may emit no change when a previous
            # DOM-only write left React's state empty.
            target.fill("", timeout=1800)
            target.fill(value, timeout=1800)
            target.press("Tab", timeout=650)
            self.page.wait_for_timeout(80)
            return bool(target.evaluate(
                """el => new Promise(resolve => requestAnimationFrame(() => resolve(
                  el.getAttribute('aria-invalid') !== 'true'
                  && (!el.validity || el.validity.valid)
                )))"""
            )) and str(target.input_value()) == value
        except Exception:  # noqa: BLE001
            return False

    def _revalidate_phone_number_after(self, field: DetectedField) -> None:
        """Drop an accepted phone number the widget clobbered on country change."""
        expected = getattr(self, "_completed_operations", {}).get("phone:number")
        if not expected:
            return
        # THE NUMBER'S OWN FIELD IS NOT A COUNTRY FIELD. This guard exists to
        # notice a subscriber number the widget wiped when its COUNTRY changed,
        # and it reads the surrounding text to recognise one. On Workday the
        # Phone Number box sits directly beneath "Country Phone Code", so its
        # context matched, and answering the number invalidated the number:
        # the receipt was dropped, the value was declared missing, and three
        # retries later a correctly filled required field ended the run.
        if self._operation_key(field) == "phone:number":
            return
        hint = normalize_text(f"{field.label} {field.context_text[:200]}")
        if not any(token in hint for token in (
            "country", "dial", "calling code", "phone code", "prefix",
            "ulke", "pays", "land", "paese", "pais",
        )):
            return
        digits = re.sub(r"[^0-9]", "", str(expected))[-7:]
        if not digits:
            return
        try:
            live = self._scope.evaluate(
                r"""
                () => [...document.querySelectorAll(
                  'input[type="tel"],input[name*="phone" i],input[id*="phone" i]'
                )].map(el => String(el.value || ''))
                """
            )
        except Exception:
            return
        if any(digits in re.sub(r"[^0-9]", "", str(value)) for value in (live or [])):
            return
        self._completed_operations.pop("phone:number", None)
        self._deferred_operations.discard("phone:number")
        # The format that was accepted is still the right one - the widget
        # wiped it, it was not rejected. Rewind the candidate rotation so the
        # rewrite repeats that format instead of trying a worse variant.
        self._phone_fill_attempts.pop("phone:number", None)
        self._phone_country_ready = False

        # Queueing the rewrite was not enough. Observed on a live Greenhouse
        # form: the guard fired, the rewrite was queued - and then the country
        # field itself failed twice and stopped the run, so the loop never came
        # back and the number stayed "90" on a submitted-looking form.
        #
        # Restore it here instead. Writing the value back is deterministic and
        # does not depend on the loop surviving whatever went wrong in the
        # field that clobbered it; the queue flags above stay as a second
        # chance if this direct write is refused.
        restored = self._restore_phone_number(str(expected))
        print(
            f"      [PHONE-GUARD] {field.label[:50]}: country change wiped the "
            f"phone number; {'restored immediately' if restored else 'queued for rewrite'}"
        )

    def _restore_phone_number(self, expected: str) -> bool:
        """Write the known-good number straight back into the subscriber box."""
        wanted = re.sub(r"[^0-9]", "", str(expected))
        if not wanted:
            return False
        try:
            written = self._scope.evaluate(
                r"""
                (wanted) => {
                  const nodes = [...document.querySelectorAll(
                    'input[type="tel"],input[name*="phone" i],input[id*="phone" i]'
                  )];
                  let done = 0;
                  for (const el of nodes) {
                    if (el.disabled || el.readOnly) continue;
                    const digits = String(el.value || '').replace(/[^0-9]/g, '');
                    // Leave a box that already holds the number alone; repair
                    // the one the widget reduced to a dial code or emptied.
                    if (digits.endsWith(wanted.slice(-7))) continue;
                    if (digits && digits.length > 4 && !wanted.endsWith(digits)) continue;
                    const setter = Object.getOwnPropertyDescriptor(
                      window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, wanted);
                    el.dispatchEvent(new Event('input', {bubbles: true}));
                    el.dispatchEvent(new Event('change', {bubbles: true}));
                    done++;
                  }
                  return done;
                }
                """,
                wanted,
            )
        except Exception:  # noqa: BLE001 - the queued rewrite is the fallback
            return False
        if not written:
            return False
        # Only claim success when the value is actually there afterwards.
        try:
            live = self._scope.evaluate(
                r"""
                () => [...document.querySelectorAll(
                  'input[type="tel"],input[name*="phone" i],input[id*="phone" i]'
                )].map(el => String(el.value || ''))
                """
            )
        except Exception:  # noqa: BLE001
            return False
        tail = wanted[-7:]
        return any(tail in re.sub(r"[^0-9]", "", str(v)) for v in (live or []))

    def _queue_learning_candidate(
        self,
        field: DetectedField,
        answer: str,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Stage one exact field answer until final submission proof exists."""
        if field.kind in {"password", "file"} or not str(answer or "").strip():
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
        # Freshly tagged live DOM is the strongest source after rerender. This
        # prevents an already-selected Workday/React combobox from re-entering
        # the operation loop merely because the extractor wrapper is stale.
        try:
            if self._live_field_matches(field, expected_answer):
                return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_operation_already_accepted")
        if field.kind in {
            "select", "combobox", "radio", "checkbox", "checkbox_group", "number"
        }:
            # Structured controls require exact live state.  Extracted wrapper
            # text can contain every option, duplicate chips, or a stale value.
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

    #: How a form spells "I would rather not say". A control sitting on one of
    #: these was not necessarily answered -- JazzHR ships its EEO selects with
    #: "Decline to answer" preselected.
    _DECLINE_VALUE_MARKERS = (
        "decline to", "prefer not", "rather not", "do not wish", "don t wish",
        "do not want to answer", "don t want to answer", "not disclosed",
        "choose not to", "keine angabe",
    )

    def _demographic_decline_is_only_the_default(self, field: DetectedField) -> bool:
        """A declined demographic the applicant has actually answered elsewhere.

        JazzHR renders Gender and Race/Ethnicity as selects whose FIRST option
        -- the one the browser selects for you -- is "Decline to answer". The
        control therefore reads as answered before anyone has touched it, so
        the engine skipped both and the applicant's recorded White/Male never
        reached the form.
        Only fires when the profile actually holds the answer AND this control
        offers it. Without a recorded fact the decline stands, which is still
        the right answer for a question the applicant has not answered.
        """
        if field.kind not in {"select", "combobox", "radio", "checkbox_group"}:
            return False
        current = normalize_text(field.value)
        if not current or not any(
            marker in current for marker in self._DECLINE_VALUE_MARKERS
        ):
            return False
        options = [str(x) for x in list(field.options or []) if str(x).strip()]
        if not options:
            return False
        try:
            from .ai.form_agent_v2 import (
                _explicit_sensitive_answer,
                _stated_spellings,
                ethnic_origin_option,
            )
            from .ai.form_agent_v2 import find_option as _agent_find_option

            personal = dict(self.answer_engine.profile.personal)
            stated = _explicit_sensitive_answer(
                f"{field.label} {str(field.context_text or '')[:200]}",
                {}, {"personal": personal},
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_demographic_decline_is_only_the_default")
            return False
        if not stated:
            return False
        if any(
            _agent_find_option(spelling, options)
            for spelling in _stated_spellings(stated[0])
        ):
            return True
        # "Ethnic Origin" offers Hispanic/Latino and its negation, and the
        # record spells the fact "White" -- a preselected decline over an
        # answer the applicant has given.
        return bool(ethnic_origin_option(stated[0], options))

    def _field_effectively_answered(
        self,
        field: DetectedField,
        *,
        expected_answer: str | None = None,
    ) -> bool:
        """Verify accepted values semantically, not merely by non-empty state."""
        current = str(field.value or "").strip()

        # A decline the applicant never chose is not an answer. Guarded by an
        # expected value: once the engine has written a decline ON PURPOSE, the
        # receipt comparison owns the field and this cannot re-open it.
        if expected_answer is None and self._demographic_decline_is_only_the_default(field):
            return False

        # A required structural dial-code is complete when 90/+90/Türkiye is
        # selected, regardless of the widget's display formatting.
        if self._is_phone_dial_field_runtime(field):
            if not current:
                return False
            digits = self._phone_digits(current)
            if digits == "90" or any(
                token in normalize_text(current)
                for token in ("turkey", "turkiye", "turquia", "turkei", "turquie")
            ):
                return bool(field.valid)
            if expected_answer:
                wanted_digits = self._phone_digits(expected_answer)
                if wanted_digits and digits == wanted_digits:
                    return bool(field.valid)
            return False

        phone_hint = normalize_text(f"{field.label} {field.context_text[:300]}")
        phone_like = field.kind == "tel" or any(token in phone_hint for token in (
            "phone", "mobile", "telephone", "telefon", "telefono", "teléfono"
        ))
        if phone_like and field.kind not in {"select", "combobox"}:
            digits = self._phone_digits(current)
            if not (10 <= len(digits) <= 15):
                return False
            error = normalize_text(field.error)
            if error and any(token in error for token in (
                "phone", "telephone", "mobile", "number format", "must be between",
                "only contain", "invalid number", "numero de telefono", "teléfono"
            )):
                return False
            if expected_answer:
                allow_local = False
                try:
                    target = self.field_locator(field.key)
                    allow_local = bool(
                        target.count()
                        and self._phone_country_verified_near_target(target)
                    )
                except Exception:
                    allow_local = False
                return self._phone_value_matches_expected(
                    current, str(expected_answer), allow_local=allow_local
                )
            # With no expected answer, explicit international numbers still need
            # to be structurally plausible; local numbers require verified +90.
            if str(current).lstrip().startswith("+"):
                return str(current).lstrip().startswith("+90") and bool(field.valid)
            try:
                target = self.field_locator(field.key)
                return bool(
                    target.count()
                    and self._phone_country_verified_near_target(target)
                    and field.valid
                )
            except Exception:
                return False

        # For ordinary text-like values, extraction can inherit stale/shared
        # aria-describedby validity from a neighbouring required field. Presence
        # + expected-value comparison below is more reliable than field.answered
        # here. Structured empty/placeholders are still rejected above/by models.
        if not str(field.value or "").strip():
            return False
        # Yer tutucu bir CEVAP DEĞİLDİR. Bazı ATS'lerde çıkarım placeholder
        # metnini değer sanabiliyor ("Enter email here"); alan o anda
        # "cevaplanmış" görünüp kuyruğa hiç girmiyor, sonra submit gate'i
        # doğru biçimde "hâlâ boş" diyor ve iş manuel'e düşüyordu.
        if self._looks_like_placeholder(str(field.value or "")):
            return False
        if not expected_answer:
            # Kırmızı doğrulama hatası taşıyan bir alan, içi dolu olsa bile
            # "cevaplanmış" sayılamaz; aksi halde düzeltme turu hiç başlamaz.
            if str(field.error or "").strip() or not field.valid:
                return False
            return field.answered or field.kind in {
                "text", "email", "url", "password", "textarea", "date", "number"
            }

        # Structured options may be rendered in another language. Resolve both
        # through the option list first, then fall back to canonical semantics.
        if field.options:
            expected_option = find_option(str(expected_answer), field.options)
            current_option = find_option(current, field.options)
            if expected_option is not None and current_option is not None:
                return normalize_text(expected_option) == normalize_text(current_option)

        if semantically_equivalent(current, str(expected_answer)):
            return True

        # Text controls should not pass verification merely because *something*
        # is present. This catches Full Name in First Name, stale prefilled
        # country/city, and similar semantic drift.
        return normalize_text(current) == normalize_text(str(expected_answer))

    def _needs_processing(self, field: DetectedField) -> bool:
        """Bir alanın bu turda işlenmesi gerekiyor mu?

        Eski koşul ``A or (B and A) or C`` biçimindeydi ve mantıksal olarak
        ``A or C``'ye eşitti; ``field.valid`` kontrolü tamamen ölüydü.  Sonuç:
        DOLU ama GEÇERSİZ (kırmızı doğrulama hatası gösteren) bir alan asla
        yeniden kuyruğa girmiyordu.  Düzeltme yalnızca doldurma anında patlarsa
        çalışıyor, sunucu tarafı / blur sonrası / Next sonrası gelen hatalar
        hiç ele alınmıyordu.

        Sınırlama önemli: hata taşıyan alan ``_field_effectively_answered``
        tarafından zaten "cevaplanmamış" sayıldığı için, deneme sınırı bu
        koşuldan ÖNCE uygulanmazsa düzeltilemeyen bir alan sonsuz döner.
        """
        # A same-session receipt is only an expected value, never acceptance
        # proof. Re-check every completed operation against the exact live
        # control. This also prevents a stale extractor snapshot from refilling
        # an already-correct phone/contact input on every cursor iteration.
        previous = getattr(self, "_completed_operations", {}).get(
            self._operation_key(field)
        )
        if previous is not None:
            try:
                return not self._operation_already_accepted(field, previous)
            except Exception:
                return True

        answered = self._field_effectively_answered(field)
        has_error = bool(str(field.error or "").strip()) or not field.valid

        # Dosya alanları: React yükleyiciler input.files'ı temizler, bu yüzden
        # "hatalı" görünmeleri normaldir; tekrarları ledger bastırır.
        if field.kind == "file":
            return not answered

        # Retry budget MUST precede prefill-correction. Otherwise an invalid
        # prefilled field bypasses the bound forever because the old early
        # _should_correct_prefilled() return never reached the attempt check.
        if has_error:
            attempts = self._operation_attempts.get(self._operation_key(field), 0)
            if attempts >= 3:
                # A REQUIRED invalid/blank field is a hard ordering barrier.
                # Dropping it from ``pending`` after the retry budget is
                # exhausted allowed the cursor to continue to lower fields and
                # eventually invoke AI/manual handling while Email/Phone/etc.
                # were still visibly empty.  Keep required fields pending: the
                # operation loop guard below will stop on THIS field with a
                # precise checkpoint instead of silently skipping it. Optional
                # invalid controls remain bounded and non-blocking.
                return bool(field.required)
            return True

        if self._should_correct_prefilled(field):
            return True
        return not answered

    @staticmethod
    def _single_choice_field(field: DetectedField) -> bool:
        if field.kind in {"radio", "select"}:
            return True
        if field.kind != "combobox":
            return False
        hint = normalize_text(f"{field.label} {field.context_text[:400]}")
        multi = (
            "select all that apply", "choose all that apply", "multiple selections",
            "select multiple", "choose multiple", "more than one", "skills",
        )
        return not any(token in hint for token in multi)

    _PLACEHOLDER_RX = re.compile(
        r"^[\s\-–—_:*]*("
        r"select( one| an option)?|choose( one| an option)?|please select|"
        r"pick( one)?|no selection|none selected|--+|"
        # JazzHR's questionnaire selects sit on "-- No answer --" and its
        # citizenship select on "No answer". Both counted as real answers, so
        # four required questions were never asked and the coverage gate
        # declared the form clean.
        r"no answer|no response|not answered|no selection made|nothing selected|"
        r"enter [a-z ]{0,24}(here)?|type [a-z ]{0,24}(here)?|"
        r"your [a-z ]{0,24}(here)?|"
        r"bitte (w[aä]hlen|ausw[aä]hlen)|ausw[aä]hlen|"
        r"s[eé]lectionner|choisir|seleccionar|selecciona|"
        r"seleziona|selecteer|kies|wybierz|v[aä]lj|v[aæ]lg|"
        r"se[cç]iniz|se[cç]im yap[iı]n[iı]z|l[uü]tfen se[cç]"
        r")[\s\-–—_:*.]*$",
        re.I,
    )

    @classmethod
    def _looks_like_placeholder(cls, value: str) -> bool:
        """Yer tutucu / 'Select One' metni cevap sayılmamalı."""
        text = " ".join(str(value or "").split())
        if not text:
            return False
        return bool(cls._PLACEHOLDER_RX.match(text))

    @staticmethod
    def _optional_field_worth_ai(field: DetectedField) -> bool:
        """Resolve optional questions only when an answer is professionally useful."""
        if field.required:
            return True
        label = normalize_text(field.label)
        # Never infer optional identity/honorific facts.  This is the root cause
        # of fields such as Oracle Title being guessed as "Doctor".
        if any(token in label for token in (
            "title", "honorific", "salutation", "middle name", "preferred name",
            "maiden name", "former name"
        )):
            return False
        if bool(field.options) and field.kind in {
            "select", "radio", "checkbox_group", "combobox"
        }:
            return True
        return field.kind == "textarea"

    @staticmethod
    def _is_explicit_blank_field(field: DetectedField) -> bool:
        text = normalize_text(f"{field.label} {field.context_text[:500]}")
        return any(phrase in text for phrase in (
            "please leave this field blank",
            "leave this field blank",
            "do not fill this field",
            "do not complete this field",
            "if you are human leave this blank",
            "honeypot",
        ))

    #: Words that identify a cover-letter surface in any of the supported
    #: application languages. Shared by the field test and the rescue guard.
    COVER_LETTER_MARKERS: tuple[str, ...] = (
        "cover letter", "motivation letter", "motivation statement",
        "why are you interested", "why you are interested",
        "why do you want to join", "why would you like to join",
        "interest in joining", "why are you applying", "why this role",
        "anschreiben", "motivationsschreiben", "lettre de motivation",
        "lettera di presentazione", "carta de presentacion",
        "motivatiebrief", "list motywacyjny", "motiveret ansogning",
        "personligt brev", "on yazi", "niyet mektubu",
    )

    @classmethod
    def _prompt_is_cover_letter(cls, text: str) -> bool:
        blob = normalize_text(text)
        return any(marker in blob for marker in cls.COVER_LETTER_MARKERS)

    def _cover_letter_label_for_key(self, key: str) -> str:
        """The control's OWN cover-letter label, read live from the DOM.

        Returns "" unless the box itself is presented as a cover letter, so the
        guard can tell "this box is a cover letter" from "some neighbour
        mentions one".
        """
        try:
            target = self._scope.locator(f'[data-eaa-field="{key}"]').first
            if not target.count():
                return ""
            own = target.evaluate(
                r"""
                node => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const bits=[];
                  if(node.id){
                    const l=document.querySelector(`label[for="${CSS.escape(node.id)}"]`);
                    if(l) bits.push(l.innerText||'');
                  }
                  bits.push(node.getAttribute('aria-label')||'');
                  bits.push(node.getAttribute('placeholder')||'');
                  bits.push(node.getAttribute('name')||'');
                  const wrap=node.closest('label,[class*="field" i],[class*="form-group" i]');
                  if(wrap) bits.push(clean(wrap.innerText).slice(0,120));
                  return clean(bits.filter(Boolean).join(' '));
                }
                """
            ) or ""
        except Exception:
            return ""
        return str(own) if self._prompt_is_cover_letter(str(own)) else ""

    @staticmethod
    def _is_cover_letter_field(field: DetectedField) -> bool:
        """Return True only for a long-text cover/motivation prompt.

        Own-label evidence dominates. Context is consulted only when the
        extractor had to use its explicit generic free-text fallback; this
        prevents an adjacent Cover Letter heading from capturing an unrelated
        textarea in a broad ATS section.
        """
        if field.kind != "textarea":
            return False
        own = normalize_text(field.label)
        markers = (
            "cover letter", "motivation letter", "motivation statement",
            "why are you interested", "why you are interested",
            "why do you want to join", "why would you like to join",
            "interest in joining", "why are you applying", "why this role",
            "anschreiben", "motivationsschreiben", "lettre de motivation",
            "lettera di presentazione", "carta de presentacion",
            # A live Spanish form headed its box "Carta de motivacion" and the
            # firewall did not know the wording, so a SALUTATION plan wrote
            # "Mr" into the applicant's motivation letter.
            "carta de motivacion", "carta de apresentacao", "carta motivacional",
            "lettera motivazionale", "motivasyon mektubu", "on yazi",
            "motivatiebrief", "list motywacyjny", "motiveret ansogning",
            "personligt brev", "motivationsbrev", "hakemuskirje",
        )
        if any(marker in own for marker in markers):
            return True
        if own not in {"application free text question", "application question", ""}:
            return False
        context = normalize_text(field.context_text[:700])
        return any(marker in context for marker in markers)

    #: A phone DEVICE-TYPE picker, which Workday labels "Phone Number" just
    #: like the number box beside it. The engine tried to select 5301234566
    #: among ["Select One", "Mobile", "Telephone", "VoIP"] and stopped the run
    #: for manual intervention on a field whose answer is one word.
    _PHONE_TYPE_WORDS = frozenset({
        "mobile", "cell", "cell phone", "cellular", "home", "home phone",
        "work", "work phone", "business", "telephone", "landline", "land line",
        "voip", "fax", "pager", "mobil", "festnetz", "privat", "geschaftlich",
        "cep", "ev",
    })

    @classmethod
    def _looks_like_phone_type_options(cls, options) -> bool:
        """True when a list offers device types rather than numbers."""
        values = [normalize_text(str(option)) for option in list(options or [])]
        values = [v for v in values if v and not cls._PLACEHOLDER_RX.match(v)]
        if len(values) < 2:
            return False
        hits = sum(1 for v in values if v in cls._PHONE_TYPE_WORDS)
        return hits >= 2 and hits >= (len(values) + 1) // 2

    #: Facts that are a piece of TEXT. A tick box asking "I have a preferred
    #: name" is a claim about the applicant, not a place to put one: the
    #: engine wrote "Yigit" into it on a live Workday form, which ticked the
    #: box and opened a preferred-name section nobody had asked for.
    _TEXT_ONLY_PROFILE_FACTS = frozenset({
        "first_name", "last_name", "full_name", "middle_name", "preferred_name",
        "email", "phone", "linkedin_url", "website", "street_address", "postal_code",
        "date_of_birth", "professional_title",
    })

    @staticmethod
    def _semantic_profile_kind(field: DetectedField) -> str:
        """Profile firewall, with the control's own shape as the last word."""
        semantic = FormEngine._semantic_profile_kind_by_label(field)
        if not semantic:
            return ""
        kind = str(getattr(field, "kind", "") or "").casefold()
        if (
            kind in {"checkbox", "checkbox_group", "radio"}
            and semantic in FormEngine._TEXT_ONLY_PROFILE_FACTS
        ):
            return ""
        # A "TITLE" CHOOSER IS ONLY THE HONORIFIC IF IT OFFERS HONORIFICS.
        #
        # "Title" is four questions wearing one word: Mr/Mrs, an academic
        # degree (DI / Mag. / BSc / PhD), a job, or a free-text box beside
        # First Name. PROFILE-FIRST runs before every planner, so whatever it
        # claims here nothing else will ever see.
        #
        # Infoniqa's "Title" offers DI (FH) / Dipl.-Ing. / Eng. / Mag. (FH) /
        # Mast. / PhD. This claimed it, went looking for the profile's "Mr"
        # among those, did not find it, and skipped the field -- so the
        # planner that knows the applicant's degree never saw it and the box
        # reached the employer empty.
        #
        # A LIST is evidence and a label is not, so a chooser keeps the
        # honorific only while its options are forms of address. Anything else
        # -- degrees, job titles, a vocabulary nobody here recognises -- is
        # released to the intent planner and the cascade, which can still
        # decline. Free-text "Title" is untouched: with no options to read,
        # the label beside First Name is the best evidence there is.
        options = list(getattr(field, "options", None) or [])
        if semantic == "honorific" and options and not looks_like_salutation_options(options):
            return ""
        return semantic

    @staticmethod
    def _semantic_profile_kind_by_label(field: DetectedField) -> str:
        """High-confidence semantic firewall for boring profile fields.

        These fields must never receive an LLM-generated paragraph or a stale
        learned answer.  The classifier deliberately prefers input type and the
        field's own label over broad surrounding section text.
        """
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:260])
        hint = f"{label} {context}".strip()
        own_intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        if own_intent in {
            "START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS",
            "SALARY_EXPECTATION", "EXPERIENCE_YEARS", "NOTICE_PERIOD",
        } and (
            field.kind == "number"
            or any(FormEngine._is_stepper_pseudo_option(x) for x in list(field.options or []))
        ):
            # A counter/rate/quantity control is never a contact phone field,
            # even when a reused React input carries stale tel/name metadata.
            return ""
        history_owned = any(marker in context for marker in (
            "employment history", "work history", "work experience",
            "professional experience", "career history", "previous employment",
            "employer 1", "employer 2", "employer 3", "employer 4",
        ))
        if history_owned and (
            label in {
                "employer", "employer name", "address city", "address/city",
                "employer address", "employer city", "from", "to", "supervisor",
                "supervisor name", "manager", "manager name", "phone", "phone number",
                "telephone", "salary", "type of work", "employment type",
                "type of employment", "reason for leaving",
                # A repeatable employment card owns these outright. Workday
                # writes "Job Title", "Company", "Location", "Role Description"
                # inside "Work Experience 1", and each one has a canonical CV
                # row behind it -- PROFILE-FIRST has no business answering them.
                "job title", "title", "position", "position title", "role",
                "company", "company name", "organization", "organisation",
                "location", "work location", "city", "city town",
                "job description", "role description", "description",
                "responsibilities", "duties", "description of duties",
                "current position", "is current position",
                "is this your current position", "i currently work here",
            }
            or re.fullmatch(r"(?:from|to)\s+mm\s*[/.-]\s*yyyy", label)
        ):
            return ""
        # A detail only a returning employee could give is not a profile fact.
        # Workday's "Please provide your Flex email address that you used when
        # you were a worker" says "email address", so this firewall filled it
        # with the applicant's personal address -- and it runs before any
        # planner, so guarding only the intent classifier would have arrived
        # after the box was written.
        if refers_to_prior_employment(label):
            return ""
        if field.kind == "email" or re.search(
            r"(^|\b)(e ?mail|email address|emailadresse"
            r"|e[- ]?posta(?: adresi)?|elektronik posta)(\b|$)", label
        ):
            return "email"
        if field.kind == "tel" or re.search(
            r"(^|\b)(phone|phone number|telephone|mobile|gsm"
            r"|telefon\w*|cep telefonu|cep no|cep numarasi)(\b|$)", label
        ):
            # Same label, different question: a device-type picker beside the
            # number box. Its options say which one this is.
            if label in {"phone type", "phone device type", "type of phone", "mobile type"} or FormEngine._looks_like_phone_type_options(getattr(field, "options", None)):
                return "phone_type"
            return "phone"
        if "linkedin" in label and any(x in label for x in ("url", "profile", "link", "linkedin")):
            return "linkedin_url"
        if field.kind == "url" and "linkedin" in hint:
            return "linkedin_url"
        if re.search(r"\b(website|portfolio|homepage)\b", label) and field.kind in {"text", "url"}:
            return "website"
        # V99 TURKISH IDENTITY LABELS.
        #
        # Turkish boards (peoplise/Aygaz, KoçSistem, Turknet, kariyer.net)
        # label identity fields "Ad" / "Soyad" / "E-posta". No classifier here
        # knew them, so those fields fell through this firewall to the LLM --
        # which once read "Ad" as EXPERIENCE_YEARS and submitted the applicant's
        # first name as "3". Identity facts must never reach a model.
        #
        # Matched as WHOLE normalized labels rather than substrings: "ad" is two
        # letters and occurs inside unrelated words (address, ad hoc, Active
        # Directory). normalize_text() already folds "Adınız" -> "adiniz" and
        # strips the required marker "*", so equality is enough here.
        if label in {
            "ad soyad", "ad-soyad", "ad/soyad", "ad ve soyad",
            "adi soyadi", "adiniz soyadiniz", "isim soyisim",
        }:
            return "full_name"
        if label in {"ad", "adi", "adiniz", "isim", "isminiz"}:
            return "first_name"
        if label in {"soyad", "soyadi", "soyadiniz", "soyisim", "soyisminiz"}:
            return "last_name"

        # V102 DATE OF BIRTH.
        #
        # There was no birth-date fact and no policy for it, so every
        # "Date of Birth *" escalated to the model and then to a manual stop
        # -- the exact failure captured on Ultahost/Keka and interviweb.
        # It is an authoritative identity fact and belongs in this firewall.
        if re.search(
            r"(^|\b)(date of birth|birth date|birthday|date of birth dd mm yyyy|dob"
            r"|dogum tarihi|geburtsdatum|geboortedatum|data di nascita"
            r"|date de naissance|fecha de nacimiento)(\b|$)", label
        ):
            return "date_of_birth"

        if re.search(r"(^|\b)(first name|given name|firstname|givenname|forename)(\b|$)", label):
            return "first_name"
        if re.search(r"(^|\b)(last name|surname|family name|lastname|familyname)(\b|$)", label):
            return "last_name"
        if re.search(r"(^|\b)(full name|applicant name|candidate name)(\b|$)", label):
            return "full_name"
        if label in {"name", "your name"}:
            return "full_name"
        if re.search(r"(^|\b)(postal code|postcode|post code|zip code|zip)(\b|$)", label):
            return "postal_code"
        if re.search(r"(^|\b)(city|town)(\b|$)", label):
            return "city"
        if re.search(r"(^|\b)(state|province|region)(\b|$)", label):
            return "state"
        # Address Line 2 is not a contact-phone fallback. Broad wrappers on
        # SuccessFactors can contain Cell Phone above Address Line 2; treating
        # surrounding text as ownership wrote +90... into the address field.
        if re.search(
            r"(^|\b)(address line 2|address 2|street address 2|second address line|"
            r"adresszusatz|addresszusatz)(\b|$)",
            label,
        ):
            return ""
        # "Email address" must not be treated as street address.
        if label == "address" or re.search(
            r"(^|\b)(street address|address line 1|street and number|"
            r"indirizzo di domicilio|indirizzo di residenza|indirizzo completo)(\b|$)",
            label,
        ):
            return "street_address"
        # A JOB title is never an honorific. "Job Title" contains the word
        # "title", so the honorific rule below claimed it and a live Workday
        # work-history row was filled with Job Title = "Mr". Any title
        # qualified by a job word belongs to employment history or to Form
        # Agent policy, never to PROFILE-FIRST.
        if re.search(
            r"(^|\b)(?:current|present|previous|prior|former|most recent|desired|"
            r"preferred|job|position|role|work|occupation|employment|professional)\s+"
            r"(?:job\s+|position\s+)?title(\b|$)",
            label,
        ) or re.search(r"(^|\b)title\s+of\s+(?:your\s+)?(?:job|position|role)(\b|$)", label):
            return ""
        if label in {"gender", "sex"} or re.search(r"(^|\b)(gender|sex)(\b|$)", label):
            return "gender"
        if re.search(r"(^|\b)(title|honorific|salutation)(\b|$)", label):
            return "honorific"
        if re.search(r"(^|\b)(middle name)(\b|$)", label):
            return "middle_name"
        if re.search(r"(^|\b)(preferred name)(\b|$)", label):
            return "preferred_name"
        return ""

    def _deterministic_profile_answer(self, field: DetectedField) -> str | None:
        semantic = self._semantic_profile_kind(field)
        if not semantic:
            return None
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}
        first = str(personal.get("first_name") or "").strip()
        last = str(personal.get("last_name") or "").strip()
        full = str(personal.get("full_name") or "").strip() or " ".join(x for x in (first, last) if x)
        country = str(personal.get("country") or personal.get("country_residence") or "").strip()
        city = str(personal.get("city") or "").strip()
        state = str(personal.get("state") or "").strip()
        district = str(personal.get("district") or personal.get("county") or "").strip()
        street = str(personal.get("street_address") or personal.get("address") or "").strip()
        if not street and (district or city or country):
            parts=[]
            for item in (district, city, country):
                if item and normalize_text(item) not in {normalize_text(x) for x in parts}:
                    parts.append(item)
            street = ", ".join(parts)
        phone = re.sub(r"\D+", "", str(personal.get("phone") or ""))
        birth = str(personal.get("date_of_birth") or "").strip()
        values = {
            "first_name": first,
            "last_name": last,
            "full_name": full,
            "email": str(personal.get("email") or "").strip(),
            "phone": phone,
            # _format_birth_date_for_field() reshapes the canonical
            # YYYY-MM-DD to whatever the control asks for (native date input,
            # dd/mm/yyyy, mm/dd/yyyy, dd.mm.jjjj ...). It existed but was never
            # wired to a caller before V102.
            "date_of_birth": (
                _format_birth_date_for_field(
                    birth, field, str(getattr(self.job, "location", "") or "")
                )
                if birth else ""
            ),
            "linkedin_url": str(personal.get("linkedin_url") or "").strip(),
            "website": str(personal.get("website") or "").strip(),
            "postal_code": str(personal.get("postal_code") or "").strip(),
            "city": city,
            "state": state,
            "street_address": street,
            # Return the site's own option: US lists commonly say Cell.
            "phone_type": next((str(option) for alias in (
                "mobile", "cell", "cell phone", "cellular", "mobile phone", "mobil", "cep",
            ) for option in field.options if normalize_text(str(option)) == alias), "Mobile"),
            "gender": str(personal.get("gender") or personal.get("sex") or "").strip(),
            "honorific": str(personal.get("honorific") or personal.get("title") or "").strip(),
            "professional_title": str(personal.get("current_position_title") or personal.get("current_job_title") or "").strip(),
            "middle_name": str(personal.get("middle_name") or "").strip(),
            "preferred_name": str(personal.get("preferred_name") or first or "").strip(),
        }
        value = str(values.get(semantic) or "").strip()
        return value or None

    def _answer_shape_safe(self, field: DetectedField, answer: str) -> bool:
        """Reject obviously cross-wired answers before they ever touch the DOM."""
        value = str(answer or "").strip()
        if not value:
            return False
        if self._is_explicit_blank_field(field):
            return False
        semantic = self._semantic_profile_kind(field)
        low = normalize_text(value)
        paragraph_markers = ("dear hiring manager", "sincerely", "kind regards", "to whom it may concern")
        if self._is_cover_letter_field(field):
            boolean_atoms = {
                "yes", "no", "true", "false", "evet", "hayir", "hayır",
                "ja", "nein", "oui", "non", "si", "sim", "nee", "nej",
            }
            # A cover letter can use many valid styles, so do not require a
            # particular greeting. It must, however, be actual prose rather
            # than an option token or a neighbouring field's tiny answer.
            return low not in boolean_atoms and len(value) >= 60 and len(value.split()) >= 10
        if semantic == "email":
            return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value))
        if semantic == "phone":
            return len(re.sub(r"\D+", "", value)) >= 9
        if semantic in {"first_name", "last_name", "full_name", "middle_name", "preferred_name"}:
            return len(value) <= 110 and "@" not in value and "\n" not in value and not any(x in low for x in paragraph_markers)
        if semantic in {"linkedin_url", "website"} or field.kind == "url":
            return bool(re.match(r"^https?://", value, re.I)) and " " not in value
        if semantic == "street_address":
            return len(value) <= 220 and not any(x in low for x in paragraph_markers) and value.count("\n") <= 1
        if semantic == "gender":
            return low in {"male", "man", "m", "erkek", "female", "woman", "f", "kadin", "kadın", "other", "non binary", "non-binary"}
        if semantic in {"city", "state", "postal_code", "honorific", "professional_title"}:
            return len(value) <= 100 and "\n" not in value and not any(x in low for x in paragraph_markers)
        if field.kind == "number":
            return bool(re.fullmatch(r"[-+]?\d+(?:[.,]\d+)?", value))
        return True

    def _clear_stale_current_employment_values(self) -> int:
        """Clear browser/ATS autofill that claims a former job is CURRENT.

        The canonical profile is sanitized from work_experience.is_current. If
        there is no current role, values such as NORTHWIND or an honorific accidentally
        sitting in "Current title" must not be trusted merely because the input is
        already non-empty.
        """
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}
        if personal.get("currently_employed") is not False:
            return 0
        self._scope = self._select_scope()
        try:
            return int(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';};
                  const rx=/(^|\b)(current company|current employer|present employer|current job title|current title|present job title|current position title)(\b|$)/i;
                  const neutral=/^(not currently employed|not employed|unemployed|n\/?a|not applicable|none)$/i;
                  let changed=0;
                  for(const el of [...document.querySelectorAll('input:not([type=hidden]):not([type=file]):not([type=password]),textarea')].filter(visible)){
                    const parts=[];
                    if(el.id){const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);if(l)parts.push(l.innerText||'');}
                    parts.push(el.getAttribute('aria-label')||'',el.getAttribute('placeholder')||'',el.name||'',el.id||'');
                    const wrap=el.closest('label,fieldset,[role=group],[class*=field i],[class*=form-group i],div');
                    if(wrap){const l=wrap.querySelector('label,legend,[class*=label i]');if(l)parts.push(l.innerText||'');}
                    const own=norm(parts.join(' '));
                    const value=clean(el.value||'');
                    if(!rx.test(own)||!value||neutral.test(value)) continue;
                    el.value='';
                    el.dispatchEvent(new Event('input',{bubbles:true}));
                    el.dispatchEvent(new Event('change',{bubbles:true}));
                    changed++;
                  }
                  return changed;
                }
                """
            ))
        except Exception:
            return 0

    def _preferred_language_rows(self) -> list[tuple[str, str, str]]:
        """Return deterministic language rows in the order we want to submit.

        The project profile stores human-friendly levels (Professional,
        Conversational) while many ATSs use LinkedIn-style proficiency labels.
        Keep the source value here and map it against each form's *real* options
        at execution time.
        """
        data = dict(getattr(self, "profile_data", {}) or {})
        prefs = dict(data.get("preferences") or {})
        if not prefs:
            try:
                prefs = dict(getattr(self.answer_engine.profile, "preferences", {}) or {})
            except Exception:
                prefs = {}
        rows: list[tuple[str, str, str]] = []
        for language, key, cefr_key in (
            ("English", "english_level", "english_cefr_level"),
            ("German", "german_level", "german_cefr_level"),
        ):
            value = str(prefs.get(key) or "").strip()
            if normalize_text(value) in {"", "none", "no", "not applicable", "n a"}:
                continue
            # The CEFR grade travels with the row. It is the more precise of
            # the two records -- German reads "Conversational" as a level and
            # "A1" as a grade -- and the scale placer prefers it.
            rows.append((language, value, str(prefs.get(cefr_key) or "").strip()))
        return rows

    @staticmethod
    def _is_language_name_field(field: DetectedField) -> bool:
        label = normalize_text(field.label)
        return (
            field.kind in STRUCTURED_KINDS
            and label in {
                "language", "language name", "spoken language", "language spoken",
                "sprache", "taal",
            }
        )

    #: What a language row calls its own skill columns. Workday splits one
    #: language into Comprehension / Overall / Reading / Speaking / Writing and
    #: names NONE of them "proficiency" -- so the deterministic resolver never
    #: recognised them, every column went to the model, and the model answered
    #: "5 - Fluent" for a language the record grades A1.
    _LANGUAGE_SKILL_LABELS: frozenset[str] = frozenset({
        "comprehension", "overall", "reading", "speaking", "writing",
        "listening", "understanding", "spoken", "written",
        "leseverstehen", "sprechen", "schreiben", "horverstehen",
        "okuma", "yazma", "konusma", "anlama",
    })

    @classmethod
    def _is_language_proficiency_field(cls, field: DetectedField) -> bool:
        label = normalize_text(field.label)
        if field.kind not in STRUCTURED_KINDS:
            return False
        if any(token in label for token in (
            "proficiency", "language level", "proficiency level", "sprachkenntnis",
            "kenntnisniveau", "taalniveau",
        )):
            return True
        # A bare skill name is only a language column INSIDE a language row.
        # "Overall" and "Reading" are ordinary words; the caller checks that a
        # Language control precedes this one before trusting the match.
        return label in cls._LANGUAGE_SKILL_LABELS

    @staticmethod
    def _is_language_fluent_flag_field(field: DetectedField) -> bool:
        """Workday's "I am fluent in this language." tick, per language row.

        It names no language and asks no level, so it reached the model as a
        bare yes/no and came back ticked for a language the record grades A1 --
        a fluency claim the applicant never made.
        """
        label = normalize_text(field.label)
        return field.kind in {"checkbox", "checkbox_group", "radio", "select"} and (
            "fluent in this language" in label
            or "i am fluent in this" in label
        )

    @staticmethod
    def _language_option_aliases(language: str) -> tuple[str, ...]:
        if normalize_text(language) == "english":
            return ("English", "Englisch", "Anglais", "Ingles", "Inglés", "Inglese")
        if normalize_text(language) == "german":
            return ("German", "Deutsch", "Almanca", "Allemand", "Tedesco", "Alemán")
        return (language,)

    @staticmethod
    def _proficiency_option_candidates(language: str, level: str) -> tuple[str, ...]:
        norm = normalize_text(level)
        if any(token in norm for token in ("native", "bilingual", "mother tongue", "c2")):
            return ("Native or bilingual proficiency", "Native", "Bilingual", "C2", level)
        if normalize_text(language) == "english" and any(token in norm for token in ("professional", "advanced", "c1")):
            return (
                "Professional working proficiency", "Full professional proficiency",
                "Professional", "Advanced", "C1", level,
            )
        if "b1" in norm:
            return (
                "B1", "Intermediate", "Conversational",
                "Limited working proficiency", level,
            )
        if "b2" in norm:
            return (
                "B2", "Upper intermediate", "Professional working proficiency",
                "Intermediate", level,
            )
        if any(token in norm for token in ("conversational", "intermediate")):
            return (
                "B1", "Intermediate", "Conversational",
                "Limited working proficiency", level,
            )
        if any(token in norm for token in ("elementary", "basic", "a1", "a2")):
            return ("Elementary proficiency", "Basic", "A2", "A1", level)
        return (level,)

    def _repeatable_language_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Resolve Language + Proficiency rows without AI.

        The row index is derived from DOM order, so this works for both a single
        pre-rendered row and additional rows mounted after a "+" click.
        """
        desired = self._preferred_language_rows()
        if not desired:
            return None
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0

        language_positions = [
            i for i, item in enumerate(fields) if self._is_language_name_field(item)
        ]
        if self._is_language_name_field(field):
            try:
                row_index = language_positions.index(field_index)
            except ValueError:
                row_index = sum(1 for pos in language_positions if pos < field_index)
            if row_index >= len(desired):
                return None
            language = desired[row_index][0]
            if field.options:
                for candidate in self._language_option_aliases(language):
                    choice = find_option(candidate, field.options)
                    if choice:
                        return choice
                return None
            return language

        if self._is_language_proficiency_field(field) or self._is_language_fluent_flag_field(field):
            preceding = [pos for pos in language_positions if pos < field_index]
            if not preceding:
                # A bare "Overall" or "Reading" with no Language control above
                # it is not a language column. Do not answer it from the
                # language record just because the word matched.
                return None
            row_index = len(preceding) - 1
            if row_index >= len(desired):
                return None
            language, level, cefr = desired[row_index]

            if self._is_language_fluent_flag_field(field):
                # Fluency is a claim, so it is made only where the record
                # supports it. English is C1; German is A1 and this stays No.
                fluent = level_is_fluent(level, cefr)
                if field.options:
                    return find_option("Yes" if fluent else "No", field.options)
                return "Yes" if fluent else "No"

            candidates = self._proficiency_option_candidates(language, level)
            if field.options:
                # Place the documented grade on the scale THIS form offers,
                # before the hand-written candidate list. Workday's own scale
                # reads "1 - Beginner / 2 - Classroom Study / 3 - Intermediate
                # / 4 - Advanced / 5 - Fluent": none of those words appear in
                # the candidates below, so every column fell through to the
                # model. The placer never reaches for a rung above the
                # documented one, which is what keeps A1 off "5 - Fluent".
                placed = language_level_option(list(field.options), level, cefr)
                if placed:
                    return placed
                for candidate in candidates:
                    choice = find_option(candidate, field.options)
                    if choice:
                        return choice
                return None
            # Custom comboboxes often expose their options only after click.
            # Seed the selector with the strongest ATS-standard label rather
            # than the profile shorthand (e.g. Professional -> Professional
            # working proficiency).
            return candidates[0] if candidates else level
        return None

    #: Which half of a split date a control is, from its own label.
    _DATE_SECTION_WORDS: dict[str, tuple[str, ...]] = {
        "month": ("month", "mm", "monat", "mois", "mese", "mes", "maand", "ay"),
        "year": ("year", "yyyy", "jahr", "annee", "année", "anno", "ano", "jaar", "yil", "yıl"),
        "day": ("day", "dd", "tag", "jour", "giorno", "dia", "dag", "gun", "gün"),
    }

    @classmethod
    def _date_section_part(cls, field: DetectedField) -> str:
        """"month" / "year" / "day" for one half of a split date control.

        Workday renders a date as two spinbuttons whose only labels are
        "Month" and "Year" -- there is no "From (MM/YYYY)" box to format. A
        Workday work-history card therefore reached Review with empty dates,
        because nothing mapped either half to the CV row it belongs to.
        """
        probe = normalize_text(
            f"{field.label} {getattr(field, 'dom_id', '')}"
        )
        if not probe:
            return ""
        # The id says it outright ("dateSectionMonth-input"); the label is the
        # bare word.
        for part, words in cls._DATE_SECTION_WORDS.items():
            if f"datesection{part}" in probe.replace(" ", ""):
                return part
        label = normalize_text(field.label)
        for part, words in cls._DATE_SECTION_WORDS.items():
            if label in words:
                return part
        return ""

    @staticmethod
    def _date_section_role(field: DetectedField) -> str:
        """"start" / "end" for a split date, read from the control's id."""
        probe = normalize_text(
            f"{getattr(field, 'dom_id', '')} {field.label}"
        ).replace(" ", "")
        if any(token in probe for token in (
            "startdate", "firstyear", "fromdate", "datefrom", "begin",
        )):
            return "start"
        if any(token in probe for token in (
            "enddate", "lastyear", "todate", "dateto", "graduation", "completion",
        )):
            return "end"
        return ""

    @classmethod
    def _date_section_value(cls, stored: str, field: DetectedField) -> str | None:
        """The month or year of a CV date, for one half of a split control."""
        part = cls._date_section_part(field)
        if not part:
            return None
        parsed = _parse_history_date(stored)
        if not parsed:
            return None
        year, month, day = parsed
        if part == "year":
            return f"{year:04d}"
        if part == "month" and month:
            return f"{month:02d}"
        if part == "day" and day:
            return f"{day:02d}"
        return None

    def _repeatable_work_history_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Map repeatable employment rows to canonical CV records by DOM order.

        Only facts actually present in ``work_experience`` are eligible.  There
        is deliberately no fallback for supervisor phone, previous salary,
        employment type or leaving reason.
        """
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        key_by_intent = {
            "WORK_HISTORY_EMPLOYER": "company",
            "WORK_HISTORY_JOB_TITLE": "job_title",
            "WORK_HISTORY_DESCRIPTION": "description",
            "WORK_HISTORY_LOCATION": "location",
            "WORK_HISTORY_START_DATE": "start_date",
            "WORK_HISTORY_END_DATE": "end_date",
            "WORK_HISTORY_CURRENT": "is_current",
        }
        source_key = key_by_intent.get(intent)
        if not source_key:
            # A split date has no intent of its own: its label is the bare word
            # "Month" or "Year". The control's id says which date it belongs to.
            role = self._date_section_role(field)
            if role and self._date_section_part(field):
                source_key = "start_date" if role == "start" else "end_date"
            else:
                return None

        rows = list((dict(getattr(self, "profile_data", {}) or {})).get("work_experience") or [])
        if not rows:
            return None
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0
        same_positions = [
            i for i, item in enumerate(fields)
            if classify_intent(
                item.label, item.context_text,
                kind=item.kind, options=list(item.options or []),
            ) == intent
        ]
        try:
            row_index = same_positions.index(field_index)
        except ValueError:
            row_index = sum(1 for pos in same_positions if pos < field_index)
        # Some ATSs collapse a saved employment card and mount only the next
        # editor. In that DOM there is always one visible Employer/Title field,
        # so pure occurrence order would keep replaying profile row 0. The local
        # Add ledger provides the missing collection index without persisting a
        # site-specific selector.
        if len(same_positions) == 1:
            expansion = int(self._repeatable_expand_attempts.get("work_history", 0) or 0)
            if expansion > 0:
                row_index = expansion - 1
        if row_index >= len(rows) or not isinstance(rows[row_index], dict):
            return None
        raw_value = rows[row_index].get(source_key)
        if source_key == "is_current" and raw_value is not None:
            return "Yes" if bool(raw_value) else "No"
        value = str(raw_value or "").strip()
        if value and source_key in {"start_date", "end_date"}:
            part = self._date_section_value(value, field)
            value = part if part is not None else _format_history_date_for_field(value, field)
        return value or None

    def _repeatable_education_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Map one repeatable education control to its canonical profile row."""
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        key_by_intent = {
            "EDUCATION_HISTORY_SCHOOL": "school",
            "EDUCATION_HISTORY_DEGREE": "degree",
            "EDUCATION_HISTORY_MAJOR": "major",
            "EDUCATION_HISTORY_DESCRIPTION": "description",
            "EDUCATION_HISTORY_LOCATION": "location",
            "EDUCATION_HISTORY_START_DATE": "start_date",
            "EDUCATION_HISTORY_END_DATE": "end_date",
            "EDUCATION_HISTORY_CURRENT": "is_current",
        }
        source_key = key_by_intent.get(intent)
        if not source_key:
            role = self._date_section_role(field)
            if role and self._date_section_part(field):
                source_key = "start_date" if role == "start" else "end_date"
            else:
                return None
        rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("education") or [])
            if isinstance(row, dict)
        ]
        if not rows:
            return None
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0
        same_positions = [
            i for i, item in enumerate(fields)
            if classify_intent(
                item.label, item.context_text,
                kind=item.kind, options=list(item.options or []),
            ) == intent
        ]
        try:
            row_index = same_positions.index(field_index)
        except ValueError:
            row_index = sum(1 for pos in same_positions if pos < field_index)
        if len(same_positions) == 1:
            expansion = int(self._repeatable_expand_attempts.get("education", 0) or 0)
            if expansion > 0:
                row_index = expansion - 1
        if row_index >= len(rows):
            return None
        raw_value = rows[row_index].get(source_key)
        if source_key == "is_current" and raw_value is not None:
            return "Yes" if bool(raw_value) else "No"
        value = str(raw_value or "").strip()
        if value and source_key in {"start_date", "end_date"}:
            part = self._date_section_value(value, field)
            value = part if part is not None else _format_history_date_for_field(value, field)
        return value or None

    def _dependent_source_detail_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Resolve generic ``Please Specify`` children from their live parent.

        Dependency semantics belong to the ordered form, not a site adapter.
        After a referral-source parent is answered, many ATSs enable a second
        control whose own label contains no domain information.  Bind only to
        the nearest preceding structured parent and only when that parent is a
        referral-source question; unrelated ``Please Specify`` fields remain
        unknown and fail closed.
        """
        own = normalize_text(field.label)
        if own not in {
            "please specify", "please specify source", "specify source",
            "please specify where", "source detail", "source details",
        }:
            return None
        try:
            index = next(
                i for i, item in enumerate(fields)
                if item.fingerprint == field.fingerprint
            )
        except StopIteration:
            return None
        parent = next((
            item for item in reversed(fields[:index])
            if item.kind in {"select", "combobox", "radio", "checkbox_group"}
        ), None)
        if parent is None:
            return None
        parent_intent = classify_intent(
            parent.label, parent.context_text,
            kind=parent.kind, options=list(parent.options or []),
        )
        parent_value = str(parent.value or "").strip()
        if (
            parent_intent != "REFERRAL_SOURCE"
            or not parent_value
            or self._looks_like_placeholder(parent_value)
        ):
            return None
        candidates = (
            "LinkedIn", "Linkedin", "LinkedIn Job Board",
            "Job board - LinkedIn", "Social media - LinkedIn",
        )
        if field.options:
            for candidate in candidates:
                choice = find_option(candidate, field.options)
                if choice:
                    return choice
            return None
        return "LinkedIn"

    #: What a repeatable section's heading says, and what proves a button
    #: belongs to a DIFFERENT one. Workday renders Work Experience, Education,
    #: Languages and Skills as four empty sections whose only control is a bare
    #: "Add" -- so a matcher that looks for the words "Add education", or that
    #: needs an existing control to anchor on, finds nothing at all and the
    #: applicant's degree and languages are never entered.
    _REPEATABLE_SECTION_WORDS: dict[str, tuple[str, str]] = {
        "work_history": (
            r"work experience|employment history|work history|professional experience"
            r"|add(?: another)? position"
            r"|career history|berufserfahrung|werkervaring|experiencia laboral"
            r"|experiencia profesional|experience professionnelle|esperienza lavorativa",
            r"education|school|degree|university|language|skill|certification|referen",
        ),
        "education": (
            r"education|school|university|degree|academic|ausbildung|bildung"
            r"|opleiding|formacion|formacao|educacao|scolarite|istruzione|formazione",
            r"work experience|employment|work history|language|skill|certification|referen",
        ),
        "languages": (
            r"language|proficiency|sprachen|sprachkenntnisse|talen|idiomas|langues"
            r"|lingue|diller",
            r"work experience|employment|education|school|degree|skill|certification",
        ),
    }

    #: One JS pass: every visible Add-ish button, walked up to its own section
    #: heading. The work-history expander proved the approach on a live
    #: Workday form; education and languages had their own weaker matchers and
    #: found nothing.
    _SECTION_ADD_JS = r"""
        ({section, wanted, forbidden}) => {
          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
          const norm=v=>clean(v).normalize('NFKD').replace(/[̀-ͯ]/g,'').toLowerCase();
          const visible=el=>{
            if(!el) return false;
            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
            return r.width>2 && r.height>2 && s.display!=='none'
              && s.visibility!=='hidden' && !el.disabled
              && el.getAttribute('aria-disabled')!=='true';
          };
          const wantedRx=new RegExp(wanted,'i');
          const forbiddenRx=new RegExp(forbidden,'i');
          const addRx=/^(?:\+\s*)?(?:add|add another|add more|hinzufugen|hinzufügen|toevoegen|ajouter|aggiungi|anadir|anadir otro|agregar|adicionar|dodaj|ekle|lagg till|lägg till|legg til|tilfoj|tilføj|lisaa|lisää)(?:\s+.{0,40})?$/i;
          const app=document.querySelector('[data-eaa-application-root="1"]')||document;
          app.querySelectorAll(`[data-eaa-repeat-add="${section}"]`)
            .forEach(el=>el.removeAttribute('data-eaa-repeat-add'));
          const buttons=[...app.querySelectorAll(
            'button,[role="button"],input[type="button"],a'
          )].filter(visible);
          for(const button of buttons){
            const own=clean(
              button.innerText||button.value||button.getAttribute('aria-label')
              ||button.getAttribute('title')||''
            );
            if(!addRx.test(own)) continue;
            // A button that names its own section decides immediately.
            const ownNorm=norm(own);
            if(wantedRx.test(ownNorm) && !forbiddenRx.test(ownNorm)){
              button.setAttribute('data-eaa-repeat-add',section);
              return true;
            }
            let node=button.parentElement;
            for(let depth=0;node&&depth<8;depth++,node=node.parentElement){
              const headings=clean([...(node.querySelectorAll?.(
                'h1,h2,h3,h4,h5,h6,legend,[class*="heading" i],[class*="section-title" i],[class*="title" i]'
              )||[])].slice(0,6).map(el=>el.innerText||el.textContent||'').join(' '));
              const probe=norm(headings||clean(node.innerText||node.textContent||'').slice(0,600));
              if(!probe) { if(node.matches?.('form,[data-eaa-application-root]')) break; continue; }
              if(wantedRx.test(probe)){
                // The nearest heading wins: an ancestor wide enough to contain
                // another section's heading is not this button's owner.
                if(forbiddenRx.test(probe)) break;
                button.setAttribute('data-eaa-repeat-add',section);
                return true;
              }
              if(forbiddenRx.test(probe)) break;
              if(node.matches?.('form,[data-eaa-application-root]')) break;
            }
          }
          return false;
        }
    """

    def _mark_section_add_button(self, section: str) -> bool:
        """Tag the Add button that belongs to one repeatable section."""
        words = self._REPEATABLE_SECTION_WORDS.get(section)
        if not words:
            return False
        wanted, forbidden = words
        try:
            return bool(self._scope.evaluate(
                self._SECTION_ADD_JS,
                {"section": section, "wanted": wanted, "forbidden": forbidden},
            ))
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_mark_section_add_button")
            return False

    def _click_section_add_button(self, section: str) -> bool:
        """Press the tagged Add button and let the caller re-observe."""
        try:
            button = self._scope.locator(f'[data-eaa-repeat-add="{section}"]').first
            if not button.count():
                return False
            if not button.is_visible(timeout=300) or not button.is_enabled(timeout=300):
                return False
            button.click(force=True, timeout=1200)
            self.page.wait_for_timeout(450)
            self._agent_live_option_cache.clear()
            return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_click_section_add_button")
            return False

    def _expand_repeatable_language_row(self, fields: list[DetectedField]) -> bool:
        """Click the local Add/+ control when another configured language remains.

        This is intentionally scoped to the nearest Language/Proficiency section;
        a page-wide "+" is never clicked.  It also verifies that a new logical
        Language control appeared before reporting progress.
        """
        desired = self._preferred_language_rows()
        if not desired:
            return False
        current = [field for field in fields if self._is_language_name_field(field)]
        if len(current) >= len(desired):
            self._repeatable_completed.add("languages")
            return False
        if self._repeatable_expand_attempts.get("languages", 0) >= len(desired) + 1:
            return False
        # An EMPTY Languages section has no control to anchor on -- Workday
        # renders the heading and a bare "Add", nothing else -- so the
        # anchor-based pass below returns nothing and the applicant's
        # languages are never entered. Open the first row by its heading.
        if not current:
            self._scope = self._select_scope()
            if self._mark_section_add_button("languages") and self._click_section_add_button("languages"):
                self._repeatable_expand_attempts["languages"] = (
                    self._repeatable_expand_attempts.get("languages", 0) + 1
                )
                self._invalidate_dom_generation("language section opened")
                print("      [COLLECTION] language section opened")
                return True
            return False

        # Do not add the next row while the current one is still incomplete.
        profs = [field for field in fields if self._is_language_proficiency_field(field)]
        if current and any(not self._field_effectively_answered(field) for field in current):
            return False
        if profs and any(field.required and not self._field_effectively_answered(field) for field in profs):
            return False

        self._scope = self._select_scope()
        before = len(current)
        try:
            marked = bool(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>2&&r.height>2&&s.display!=='none'&&s.visibility!=='hidden';};
                  document.querySelectorAll('[data-eaa-repeat-add="language"]').forEach(el=>el.removeAttribute('data-eaa-repeat-add'));
                  const controls=[...document.querySelectorAll('select,[role="combobox"],[aria-haspopup="listbox"]')].filter(visible);
                  const anchors=controls.filter(el=>{
                    const id=el.id||'';
                    const lab=id?document.querySelector(`label[for="${CSS.escape(id)}"]`):null;
                    const wrap=el.closest('fieldset,[role="group"],[class*="field" i],[class*="form" i],div');
                    const t=norm([lab?.innerText,el.getAttribute('aria-label'),wrap?.querySelector('label')?.innerText].filter(Boolean).join(' '));
                    return /(^|\b)language(\b|$)|proficiency/.test(t);
                  });
                  if(!anchors.length) return false;
                  let roots=[];
                  for(const anchor of anchors.slice(0,8)){
                    let node=anchor.parentElement;
                    for(let depth=0;node&&depth<7;depth++,node=node.parentElement){
                      const t=norm((node.innerText||'').slice(0,2200));
                      if(/language/.test(t)&&/proficiency/.test(t)) roots.push(node);
                    }
                  }
                  roots=[...new Set(roots)].sort((a,b)=>a.querySelectorAll('*').length-b.querySelectorAll('*').length);
                  for(const root of roots.slice(0,10)){
                    const buttons=[...root.querySelectorAll('button,[role="button"]')].filter(visible);
                    let best=null,bestScore=-1;
                    for(const btn of buttons){
                      const text=norm([btn.innerText,btn.getAttribute('aria-label'),btn.getAttribute('title'),btn.getAttribute('data-testid')].filter(Boolean).join(' '));
                      if(/remove|delete|minus|trash|close|clear/.test(text)) continue;
                      let score=0;
                      if(/add.{0,18}language|language.{0,18}add/.test(text)) score+=30;
                      if(text==='+'||/\badd\b/.test(text)) score+=18;
                      const raw=clean(btn.innerText||btn.getAttribute('aria-label')||btn.getAttribute('title')||'');
                      if(raw==='+'||raw==='＋') score+=25;
                      const r=btn.getBoundingClientRect();
                      if(r.width<=70&&r.height<=70&&btn.querySelector('svg')) score+=7;
                      if(score>bestScore){best=btn;bestScore=score;}
                    }
                    if(best&&bestScore>=7){best.setAttribute('data-eaa-repeat-add','language');return true;}
                  }
                  return false;
                }
                """
            ))
        except Exception:
            marked = False
        if not marked:
            return False
        self._repeatable_expand_attempts["languages"] = self._repeatable_expand_attempts.get("languages", 0) + 1
        try:
            button = self._scope.locator('[data-eaa-repeat-add="language"]').first
            if not button.count() or not button.is_visible() or not button.is_enabled():
                return False
            button.click(force=True, timeout=1200)
            self.page.wait_for_timeout(140)
            refreshed = self.extract_fields()
            after = len([item for item in refreshed if self._is_language_name_field(item)])
            if after > before:
                print(f"      [COLLECTION] language row added: {before} -> {after}")
                self._agent_live_option_cache.clear()
                return True
        except Exception:
            return False
        return False

    def _clear_obvious_semantic_corruption(self) -> int:
        """Remove values that can only be the result of a cross-field mapping bug."""
        self._scope = self._select_scope()
        try:
            return int(self._scope.evaluate(r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';};
                  const controlCount=root=>root?.querySelectorAll
                    ? [...root.querySelectorAll('input:not([type=hidden]),textarea,select,[role=combobox]')].filter(visible).length
                    : 0;
                  const geometricLabel=el=>{
                    try{
                      const r=el.getBoundingClientRect();
                      const rows=[...document.querySelectorAll('label,legend,p,span,small,div')]
                        .filter(x=>x!==el&&!x.contains(el)&&visible(x)&&!x.querySelector('input,textarea,select,button'))
                        .map(x=>({x,t:clean(x.innerText||x.textContent||''),q:x.getBoundingClientRect()}))
                        .filter(o=>{
                          if(!o.t||o.t.length>140||o.t.replace(/[^A-Za-z0-9\u00c0-\u024f]/g,'').length<2)return false;
                          const oy=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const cy=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const left=r.left-o.q.right;
                          const above=r.top-o.q.bottom;
                          const ox=Math.min(r.right,o.q.right)-Math.max(r.left,o.q.left);
                          return ((oy>0||cy<=24)&&left>=-12&&left<=380)
                            ||(above>=-3&&above<=110&&ox>Math.min(30,r.width*.2));
                        })
                        .map(o=>{
                          const oy=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const cy=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const left=r.left-o.q.right;
                          const row=(oy>0||cy<=24)&&left>=-12&&left<=380;
                          return {...o,score:(o.x.matches('label,legend')?0:30)+(row?cy*3+Math.abs(left):500+Math.abs(r.top-o.q.bottom))};
                        }).sort((a,b)=>a.score-b.score);
                      return rows[0]?.t||'';
                    }catch(_){return '';}
                  };
                  let changed=0;
                  for(const el of [...document.querySelectorAll('input:not([type=file]):not([type=hidden]):not([type=password]),textarea')].filter(visible)){
                    const value=String(el.value||'').trim();
                    if(!value) continue;
                    const parts=[];
                    if(el.id){const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);if(l)parts.push(l.innerText||'');}
                    parts.push(el.getAttribute('aria-label')||'',el.getAttribute('placeholder')||'',el.name||'',el.id||'');
                    const wrap=el.closest('label,fieldset,[role=group],[class*=field i],[class*=form-group i],div');
                    if(wrap&&controlCount(wrap)<=1){const l=wrap.querySelector('label,legend,[class*=label i]');if(l)parts.push(l.innerText||'');}
                    const geometric=geometricLabel(el);if(geometric)parts.push(geometric);
                    const hint=norm(parts.join(' '));
                    const low=norm(value);
                    let bad=false;
                    if(/leave this field blank|do not fill this field|honeypot/.test(hint)) bad=true;
                    else if((el.type==='email'||/\bemail\b/.test(hint)) && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) bad=true;
                    else if(/linkedin/.test(hint) && /url|profile|link|linkedin/.test(hint) && !/^https?:\/\//i.test(value)) bad=true;
                    else if(/(^|\b)(address|street address|address line 1)(\b|$)/.test(hint) && !/email address/.test(hint) && (/dear hiring manager|sincerely|kind regards/.test(low)||value.length>260)) bad=true;
                    else if(/cover letter|motivation letter|motivation statement|why (?:are|were) you interested|why (?:do|would) you want to join|interest in joining|why (?:are|were) you applying|why this role/.test(hint)
                      && /^(yes|no|true|false|evet|hayir|hayır|ja|nein|oui|non|si|sim|nee|nej)$/.test(low)) bad=true;
                    else if(/(^|\b)(first name|last name|surname|family name|full name|name)(\b|$)/.test(hint)
                      && (value.includes('@')||/dear hiring manager|sincerely/.test(low)||value.length>130
                        || /^(yes|no|true|false|evet|hayir|hayır|turkey|turkiye)$/.test(low))) bad=true;
                    else if(/(^|\b)(phone|phone number|telephone|mobile|gsm)(\b|$)/.test(hint)
                      && (/[^\d\s()+\-./]/.test(value) || (value.match(/\+/g)||[]).length>1 || String(value).replace(/\D/g,'').length>15)) bad=true;
                    else if(/(^|\b)(address line 2|address 2|street|street address|city|state|province|postal|zip)(\b|$)/.test(hint)
                      && !/phone|mobile|telephone/.test(hint)
                      && /^\+?[\d\s()\-./]{9,}$/.test(value)
                      && String(value).replace(/\D/g,'').length>=9) bad=true;
                    if(bad){
                      el.value='';
                      el.dispatchEvent(new Event('input',{bubbles:true}));
                      el.dispatchEvent(new Event('change',{bubbles:true}));
                      changed++;
                    }
                  }
                  return changed;
                }
            """))
        except Exception:
            return 0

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
                self._deferred_operations.add(self._operation_key(field))
                continue

            # Composite phone widgets often expose a hidden 200-country select
            # labelled simply "Phone Number".  Resolve that structural dial
            # control locally; it is not a semantic question and must never burn
            # FAST/HEAVY AI calls.
            if self._is_phone_dial_field_runtime(field):
                phone_dial_attempts[field.fingerprint] = phone_dial_attempts.get(field.fingerprint, 0) + 1
                dial_choice = self._turkey_dial_option(field.options)
                handled = False
                try:
                    if self._ensure_phone_country_selector():
                        handled = True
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
                            raise ManualCheckpoint(
                                f"Form Agent bu zorunlu alan için doğrulanabilir gerçek bulamadı: {field.label}",
                                code="form_agent_manual_required", recoverable=True,
                            )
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

    def apply_profile_proposal(
        self,
        answer: str,
        *,
        matched_fact_key: str = "",
        canonical_question_key: str = "",
    ) -> bool:
        """Apply a PROFILE-resolved fact to exactly one compatible field.

        The model does not choose the factual value; PROFILE only cites a safe
        fact key and Python resolves its value.  This method merely binds that
        value to the current DOM.  Ambiguous matches fail closed.
        """
        fields = [f for f in self.extract_fields() if f.required and not f.answered]
        if not fields or not str(answer or "").strip():
            return False

        key = normalize_text(matched_fact_key or canonical_question_key)
        aliases: dict[str, tuple[str, ...]] = {
            "first_name": ("first name", "given name", "vorname", "voornaam"),
            "last_name": ("last name", "surname", "family name", "nachname"),
            "country_citizenship": ("citizenship", "nationality", "country region of citizenship"),
            "country_residence": ("country of residence", "country region of residence", "residence country"),
            "gender": ("gender", "geschlecht", "geslacht"),
            "english_level": ("english",),
            "german_level": ("german", "deutsch"),
            "willing_to_relocate": ("relocat", "umzug", "umzugs"),
            "relocation_availability": ("relocat", "umzug", "umzugs"),
            "driving_license": ("driving license", "driving licence", "fuhrerschein", "führerschein"),
        }
        markers = aliases.get(key, ())
        candidates = []
        for field in fields:
            text = normalize_text(f"{field.label} {field.context_text[:400]}")
            if markers and any(normalize_text(marker) in text for marker in markers):
                candidates.append(field)

        # If PROFILE was invoked for exactly one unresolved required field, the
        # single-field case is safe even when the site's label wording is novel.
        if not candidates and len(fields) == 1:
            candidates = fields
        if len(candidates) != 1:
            return False

        field = candidates[0]
        self.scroll_to_field(field.key)
        try:
            self._fill_field_with_recovery(field, str(answer))
        except Exception:
            return False
        refreshed = self._verify_field(field)
        return refreshed is None or self._field_effectively_answered(
            refreshed, expected_answer=str(answer)
        )

    def _rescue_core_contact_fields(
        self, *, before_top: float | None = None, before_key: str = "",
    ) -> int:
        """Fill blank profile-backed contact controls directly from the live DOM.

        This is deliberately NOT an AI fallback. It is a deterministic bridge
        between the rendered form and the canonical applicant profile for the
        small set of facts that are never ambiguous: name, email, phone, city.

        Why this exists: eRecruiter/Recruitee often render the visible label and
        red required star outside the input's semantic container. The extractor
        can therefore classify Email/Phone/Last Name as optional/unlabeled and
        skip them, while the final DOM gate correctly reports them as blank.
        """
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}
        first = str(personal.get("first_name") or "").strip()
        last = str(personal.get("last_name") or "").strip()
        full = str(personal.get("full_name") or "").strip() or " ".join(x for x in (first, last) if x)
        email = str(personal.get("email") or "").strip()
        phone = re.sub(r"\D+", "", str(personal.get("phone") or ""))
        phone_cc = re.sub(r"\D+", "", str(personal.get("phone_country_code") or "+90")) or "90"
        city = str(personal.get("city") or personal.get("state") or "").strip()
        values = {
            "first_name": first,
            "last_name": last,
            "full_name": full,
            "email": email,
            "phone": phone,
            "city": city,
        }
        if not any(values.values()):
            return 0

        self._scope = self._select_scope()
        try:
            found = self._scope.evaluate(
                r"""
                ({beforeTop, beforeKey}) => {
                  const cursorNode = beforeKey
                    ? document.querySelector(`[data-eaa-field="${CSS.escape(beforeKey)}"]`)
                    : null;
                  // Prefer the live element; fall back to the supplied number
                  // translated into the current frame when the node is gone.
                  const cursorAbsTop = cursorNode
                    ? cursorNode.getBoundingClientRect().top + window.scrollY
                    : (Number.isFinite(beforeTop) ? beforeTop + window.scrollY : Infinity);
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>2 && r.height>2 && s.display!=='none' && s.visibility!=='hidden';
                  };
                  document.querySelectorAll('[data-eaa-core-contact]').forEach(
                    el=>el.removeAttribute('data-eaa-core-contact')
                  );
                  const applicationRoot=document.querySelector('[data-eaa-application-root="1"]')||document;
                  const excludedRegion=el=>{
                    if(el.closest?.('footer,[role="contentinfo"]')) return true;
                    const owner=el.closest?.('form,[role="form"],[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                    if(!owner || owner===applicationRoot) return false;
                    const text=norm(owner.innerText||owner.textContent||'');
                    const strong=/resume|curriculum vitae|cover letter|work experience|education|application question/.test(text)
                      || !!owner.querySelector('input[type="file"]');
                    return /newsletter|subscribe|job alert|marketing|promotional|sign in|log in|member login/.test(text) && !strong;
                  };
                  const controls=[...applicationRoot.querySelectorAll(
                    'input:not([type="hidden"]):not([type="file"]):not([type="password"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]),textarea'
                  )].filter(el=>visible(el)&&!excludedRegion(el));

                  const controlCount=root=>{
                    if(!root?.querySelectorAll) return 0;
                    return [...root.querySelectorAll(
                      'input:not([type="hidden"]),textarea,select,[role="combobox"],[contenteditable="true"]'
                    )].filter(visible).length;
                  };
                  const geometricText=el=>{
                    try{
                      const r=el.getBoundingClientRect();
                      const candidates=[...applicationRoot.querySelectorAll('label,legend,p,span,small,div')]
                        .filter(x=>x!==el && !x.contains(el) && visible(x)
                          && !x.querySelector?.('input,textarea,select,button,[role="combobox"]'))
                        .map(x=>({x,t:clean(x.innerText||x.textContent||''),q:x.getBoundingClientRect()}))
                        .filter(o=>{
                          if(!o.t || o.t.length>140
                             || o.t.replace(/[^A-Za-z0-9\u00c0-\u024f]/g,'').length<2) return false;
                          const overlapY=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const centerY=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const leftGap=r.left-o.q.right;
                          const row=(overlapY>0 || centerY<=24) && leftGap>=-12 && leftGap<=380;
                          const above=r.top-o.q.bottom;
                          const overlapX=Math.min(r.right,o.q.right)-Math.max(r.left,o.q.left);
                          return row || (above>=-3 && above<=110 && overlapX>Math.min(30,r.width*.2));
                        })
                        .map(o=>{
                          const overlapY=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const centerY=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const leftGap=r.left-o.q.right;
                          const row=(overlapY>0 || centerY<=24) && leftGap>=-12 && leftGap<=380;
                          const tag=o.x.matches?.('label,legend') ? 0 : 30;
                          return {...o,score:row ? tag+centerY*3+Math.abs(leftGap)
                            : tag+500+Math.abs(r.top-o.q.bottom)};
                        })
                        .sort((a,b)=>a.score-b.score);
                      return clean(candidates[0]?.t||'');
                    }catch(_){ return ''; }
                  };
                  const nearbyText=el=>{
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    const labelled=clean(el.getAttribute('aria-labelledby'));
                    if(labelled){
                      const text=clean(labelled.split(/\s+/).map(id=>{
                        const n=document.getElementById(id);
                        return n?.innerText||n?.textContent||'';
                      }).join(' '));
                      if(text) return text;
                    }
                    const owner=el.closest?.('label');
                    if(owner && controlCount(owner)<=1){
                      const text=clean(owner.innerText||owner.textContent||'');
                      if(text) return text;
                    }
                    const wrap=el.closest?.(
                      'fieldset,[role="group"],[class*="field" i],[class*="form-group" i],'
                      +'[class*="input" i],[class*="question" i],div'
                    );
                    if(wrap && controlCount(wrap)<=1){
                      const lab=wrap.querySelector?.('label,legend,[class*="label" i]');
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    return geometricText(el);
                  };

                  const historyOwner=el=>{
                    const rx=/(employment history|work history|work experience|professional experience|career history|previous employment|employer\s*[1-9])/i;
                    let node=el.parentElement;
                    for(let depth=0;node&&depth<6;depth++,node=node.parentElement){
                      const count=controlCount(node);
                      if(count>0&&count<=20){
                        const heading=clean([
                          ...(node.querySelectorAll?.('h1,h2,h3,h4,h5,h6,legend,[class*="section" i],[class*="heading" i]')||[])
                        ].slice(0,4).map(x=>x.innerText||x.textContent||'').join(' '));
                        if(rx.test(heading)) return true;
                      }
                      if(node.matches?.('form')) break;
                    }
                    return false;
                  };

                  const stepperOwner=el=>{
                    const questionRx=/(hours? per week|hourly rate|in days|how soon|start (?:the )?work|availability|weekly hours|expected rate)/i;
                    const actionRx=/^(?:\+|＋|-|−|–|—|plus|minus|increase|decrease|increment|decrement)$/i;
                    let node=el.parentElement;
                    for(let depth=0;node&&depth<6;depth++,node=node.parentElement){
                      const count=controlCount(node);
                      if(count>0&&count<=8){
                        const text=clean(node.innerText||node.textContent||'');
                        const actions=[...(node.querySelectorAll?.('button,[role="button"],input[type="button"]')||[])]
                          .filter(visible)
                          .map(btn=>clean(btn.innerText||btn.value||btn.getAttribute('aria-label')||''))
                          .filter(value=>actionRx.test(value));
                        if(questionRx.test(text) && actions.length>=2) return true;
                      }
                      if(node.matches?.('form')) break;
                    }
                    return false;
                  };

                  const raw=[];
                  for(const el of controls){
                    // V101 ORDER BOUNDARY IN ONE COORDINATE FRAME.
                    //
                    // getBoundingClientRect() is VIEWPORT relative, while the
                    // incoming beforeTop was captured by an earlier
                    // extract_fields() at a different scroll offset. Comparing
                    // them let a field far below the cursor measure a small top
                    // after scrolling and be filled out of order -- the observed
                    // failure where every required question above was skipped
                    // and only "In which country do you currently work?" at the
                    // bottom of the form got answered.
                    //
                    // cursorAbsTop is measured live, in THIS layout pass, from
                    // the cursor control itself, so both sides are absolute
                    // document coordinates and the boundary is scroll-proof.
                    if(Number.isFinite(cursorAbsTop)
                       && el.getBoundingClientRect().top + window.scrollY
                          > cursorAbsTop + 12) continue;
                    // THE CURSOR FIELD BELONGS TO THE ORDERED PASS.
                    //
                    // The boundary above is inclusive, so the very field the
                    // ordered loop was about to answer got rescued here first
                    // and then answered again a moment later. Every contact
                    // field was written twice, and each write paid for its own
                    // full rescan: "[CONTACT-RESCUE] first_name ... /
                    // [PROFILE-FIRST] first_name: Yigit" back to back, four
                    // times over, before the first real question was reached.
                    if(cursorNode && (el===cursorNode
                       || el.contains?.(cursorNode)
                       || cursorNode.contains?.(el))) continue;
                    const type=norm(el.getAttribute('type'));
                    const ac=norm(el.getAttribute('autocomplete'));
                    const ownLabel=norm(nearbyText(el));
                    const hint=norm([
                      ownLabel, el.name, el.id, ac,
                      el.getAttribute('aria-label'), el.getAttribute('placeholder'),
                      el.getAttribute('data-testid'), el.getAttribute('data-qa'),
                      el.getAttribute('data-automation-id')
                    ].filter(Boolean).join(' '));
                    const value=clean(el.value || (el.isContentEditable ? el.innerText : ''));
                    const explicitNonPhone=/\b(address|address line|street|city|town|state|province|region|postal|postcode|zip|first name|last name|email)\b/.test(ownLabel)
                      && !/\b(phone|telephone|mobile|telefon|gsm)\b/.test(ownLabel);
                    let semantic='';
                    if(type==='email' || ac==='email' || /\b(e-?mail|email address|emailadresse|adres e-?mail)\b/.test(hint)) semantic='email';
                    else if(type==='tel' || ac.startsWith('tel') || (!explicitNonPhone && /\b(phone|phone number|telephone|mobile|telefon|numer telefonu|gsm)\b/.test(hint))) semantic='phone';
                    else if(ac==='given-name' || /\b(first name|given name|firstname|givenname|imie|imię|vorname|prenom)\b/.test(hint)) semantic='first_name';
                    else if(ac==='family-name' || /\b(last name|surname|family name|lastname|familyname|nazwisko|nachname|achternaam|cognome|apellido)\b/.test(hint)) semantic='last_name';
                    else if(ac==='name' || /\b(full name|fullname|applicant name|candidate name|imie i nazwisko|imię i nazwisko)\b/.test(hint)) semantic='full_name';
                    else if(ac==='address-level2' || /\b(city|town|miasto|stadt|ville|citta|ciudad)\b/.test(hint)) semantic='city';
                    else if(/^name$|\byour name\b/.test(hint)) semantic='generic_name';
                    if(historyOwner(el) && (semantic==='phone' || semantic==='city')) continue;
                    if(stepperOwner(el) && semantic==='phone') continue;

                    // A split phone widget may pre-populate only its dial code
                    // (e.g. Recruitee shows Ireland +353). That is NOT an
                    // applicant phone number and must be repaired rather than
                    // treated as a completed field.
                    const dialOnly = semantic==='phone' && /^\+\s*\d{1,4}$/.test(value);
                    if(value && !dialOnly) continue;
                    raw.push({el,semantic,hint,value,dialOnly});
                  }
                  const hasLast=raw.some(x=>x.semantic==='last_name');
                  const out=[];
                  const used=new Set();
                  for(const item of raw){
                    let semantic=item.semantic;
                    if(semantic==='generic_name') semantic=hasLast ? 'first_name' : 'full_name';
                    if(!semantic || used.has(semantic)) continue;
                    item.el.setAttribute('data-eaa-core-contact', semantic);
                    used.add(semantic);
                    out.push({semantic,hint:item.hint.slice(0,180)});
                  }
                  return out;
                }
                """,
                {"beforeTop": before_top, "beforeKey": before_key or ""},
            ) or []
        except Exception:
            return 0

        repaired = 0
        for item in found:
            semantic = str(item.get("semantic") or "")
            value = str(values.get(semantic) or "")
            if not semantic or not value:
                continue
            attempts = self._core_contact_rescue_attempts.get(semantic, 0)
            if attempts >= 3:
                continue
            self._core_contact_rescue_attempts[semantic] = attempts + 1
            try:
                loc = self._scope.locator(
                    f'[data-eaa-core-contact="{semantic}"]'
                ).first
                if not loc.count() or not loc.is_visible(timeout=300):
                    continue
                fill_value = value
                if semantic == "phone":
                    try:
                        country_ok = bool(self._ensure_phone_country_selector())
                    except Exception:
                        country_ok = False
                    if not country_ok and phone:
                        fill_value = f"+{phone_cc}{phone.lstrip('0')}"
                loc.fill(fill_value, timeout=1200)
                try:
                    loc.press("Tab", timeout=500)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_rescue_core_contact_fields")
                self.page.wait_for_timeout(50)
                current = str(loc.input_value(timeout=500) or "").strip()
                current_digits = re.sub(r"\D+", "", current)
                accepted = bool(current)
                if semantic == "phone":
                    # +90 / +353 alone is just a dial prefix. Require a real
                    # subscriber number before claiming the repair succeeded.
                    accepted = len(current_digits) >= 9
                if accepted:
                    repaired += 1
                    print(f"      [CONTACT-RESCUE] {semantic}: filled from profile")
            except Exception as exc:
                print(f"      [CONTACT-RESCUE] {semantic} failed: {type(exc).__name__}")
        return repaired

    def _rescue_profile_identity_fields(
        self, *, before_top: float | None = None, before_key: str = "",
    ) -> int:
        """Fill high-confidence profile-backed identity/location URL fields.

        This is intentionally DOM-first and deterministic.  A LinkedIn URL,
        postal code or street address is a known applicant fact; routing it
        through extractor heuristics and then AI created needless failure
        modes on custom React forms.  Only strong semantic matches are touched,
        and existing non-placeholder values are never overwritten.
        """
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}

        values = {
            "linkedin_url": str(personal.get("linkedin_url") or "").strip(),
            # Generic Website/Portfolio is not the same semantic field as a
            # LinkedIn profile. Leave it blank unless the profile has a real
            # website value; dedicated LinkedIn fields are handled separately.
            "website": str(personal.get("website") or "").strip(),
            "street_address": str(personal.get("street_address") or "").strip(),
            "postal_code": str(personal.get("postal_code") or "").strip(),
            "state": str(personal.get("state") or "").strip(),
            "city": str(personal.get("city") or "").strip(),
        }
        if not any(values.values()):
            return 0

        self._scope = self._select_scope()
        try:
            rows = self._scope.evaluate(
                r"""
                ({beforeTop, beforeKey}) => {
                  const cursorNode = beforeKey
                    ? document.querySelector(`[data-eaa-field="${CSS.escape(beforeKey)}"]`)
                    : null;
                  // Prefer the live element; fall back to the supplied number
                  // translated into the current frame when the node is gone.
                  const cursorAbsTop = cursorNode
                    ? cursorNode.getBoundingClientRect().top + window.scrollY
                    : (Number.isFinite(beforeTop) ? beforeTop + window.scrollY : Infinity);
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>2 && r.height>2 && s.display!=='none'
                      && s.visibility!=='hidden' && !el.disabled && !el.readOnly;
                  };
                  const placeholderLike=(value,placeholder)=>{
                    const v=norm(value), p=norm(placeholder);
                    if(!v) return true;
                    if(p && v===p) return true;
                    return /^(enter|type|your|please enter|please type)\b/.test(v)
                      && v.length<90;
                  };
                  const controlCount=root=>{
                    if(!root?.querySelectorAll) return 0;
                    return [...root.querySelectorAll(
                      'input:not([type="hidden"]),textarea,select,[role="combobox"],[contenteditable="true"]'
                    )].filter(visible).length;
                  };
                  const applicationRoot=document.querySelector('[data-eaa-application-root="1"]')||document;
                  const excludedRegion=el=>{
                    if(el.closest?.('footer,[role="contentinfo"]')) return true;
                    const owner=el.closest?.('form,[role="form"],[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                    if(!owner || owner===applicationRoot) return false;
                    const text=norm(owner.innerText||owner.textContent||'');
                    const strong=/resume|curriculum vitae|cover letter|work experience|education|application question/.test(text)
                      || !!owner.querySelector('input[type="file"]');
                    return /newsletter|subscribe|job alert|marketing|promotional|sign in|log in|member login/.test(text) && !strong;
                  };
                  const geometricText=el=>{
                    try{
                      const r=el.getBoundingClientRect();
                      const candidates=[...applicationRoot.querySelectorAll('label,legend,p,span,small,div')]
                        .filter(x=>x!==el && !x.contains(el) && visible(x)
                          && !x.querySelector?.('input,textarea,select,button,[role="combobox"]'))
                        .map(x=>({x,t:clean(x.innerText||x.textContent||''),q:x.getBoundingClientRect()}))
                        .filter(o=>{
                          if(!o.t || o.t.length>140
                             || o.t.replace(/[^A-Za-z0-9\u00c0-\u024f]/g,'').length<2) return false;
                          const overlapY=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const centerY=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const leftGap=r.left-o.q.right;
                          const row=(overlapY>0 || centerY<=24) && leftGap>=-12 && leftGap<=380;
                          const above=r.top-o.q.bottom;
                          const overlapX=Math.min(r.right,o.q.right)-Math.max(r.left,o.q.left);
                          return row || (above>=-3 && above<=110 && overlapX>Math.min(30,r.width*.2));
                        })
                        .map(o=>{
                          const overlapY=Math.min(r.bottom,o.q.bottom)-Math.max(r.top,o.q.top);
                          const centerY=Math.abs((r.top+r.bottom-o.q.top-o.q.bottom)/2);
                          const leftGap=r.left-o.q.right;
                          const row=(overlapY>0 || centerY<=24) && leftGap>=-12 && leftGap<=380;
                          const tag=o.x.matches?.('label,legend') ? 0 : 30;
                          return {...o,score:row ? tag+centerY*3+Math.abs(leftGap)
                            : tag+500+Math.abs(r.top-o.q.bottom)};
                        })
                        .sort((a,b)=>a.score-b.score);
                      return clean(candidates[0]?.t||'');
                    }catch(_){ return ''; }
                  };
                  const nearbyText=el=>{
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    const labelled=clean(el.getAttribute('aria-labelledby'));
                    if(labelled){
                      const text=clean(labelled.split(/\s+/).map(id=>{
                        const n=document.getElementById(id);
                        return n?.innerText||n?.textContent||'';
                      }).join(' '));
                      if(text) return text;
                    }
                    const owner=el.closest?.('label');
                    if(owner && controlCount(owner)<=1){
                      const text=clean(owner.innerText||owner.textContent||'');
                      if(text) return text;
                    }
                    const wrap=el.closest?.(
                      'fieldset,[role="group"],[class*="field" i],'
                      +'[class*="form-group" i],[class*="input" i],'
                      +'[class*="question" i],div'
                    );
                    if(wrap && controlCount(wrap)<=1){
                      const lab=wrap.querySelector?.('label,legend,[class*="label" i]');
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    return geometricText(el);
                  };

                  const historyOwner=el=>{
                    const rx=/(employment history|work history|work experience|professional experience|career history|previous employment|employer\s*[1-9])/i;
                    let node=el.parentElement;
                    for(let depth=0;node&&depth<6;depth++,node=node.parentElement){
                      const count=controlCount(node);
                      if(count>0&&count<=20){
                        const heading=clean([
                          ...(node.querySelectorAll?.('h1,h2,h3,h4,h5,h6,legend,[class*="section" i],[class*="heading" i]')||[])
                        ].slice(0,4).map(x=>x.innerText||x.textContent||'').join(' '));
                        if(rx.test(heading)) return true;
                      }
                      if(node.matches?.('form')) break;
                    }
                    return false;
                  };

                  document.querySelectorAll('[data-eaa-profile-rescue]').forEach(
                    el=>el.removeAttribute('data-eaa-profile-rescue')
                  );
                  const controls=[...applicationRoot.querySelectorAll(
                    'input:not([type="hidden"]):not([type="file"]):not([type="password"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]),textarea'
                  )].filter(el=>visible(el)&&!excludedRegion(el));
                  const out=[];
                  const used=new Set();
                  for(const el of controls){
                    // V101 ORDER BOUNDARY IN ONE COORDINATE FRAME.
                    //
                    // getBoundingClientRect() is VIEWPORT relative, while the
                    // incoming beforeTop was captured by an earlier
                    // extract_fields() at a different scroll offset. Comparing
                    // them let a field far below the cursor measure a small top
                    // after scrolling and be filled out of order -- the observed
                    // failure where every required question above was skipped
                    // and only "In which country do you currently work?" at the
                    // bottom of the form got answered.
                    //
                    // cursorAbsTop is measured live, in THIS layout pass, from
                    // the cursor control itself, so both sides are absolute
                    // document coordinates and the boundary is scroll-proof.
                    if(Number.isFinite(cursorAbsTop)
                       && el.getBoundingClientRect().top + window.scrollY
                          > cursorAbsTop + 12) continue;
                    // THE CURSOR FIELD BELONGS TO THE ORDERED PASS.
                    //
                    // The boundary above is inclusive, so the very field the
                    // ordered loop was about to answer got rescued here first
                    // and then answered again a moment later. Every contact
                    // field was written twice, and each write paid for its own
                    // full rescan: "[CONTACT-RESCUE] first_name ... /
                    // [PROFILE-FIRST] first_name: Yigit" back to back, four
                    // times over, before the first real question was reached.
                    if(cursorNode && (el===cursorNode
                       || el.contains?.(cursorNode)
                       || cursorNode.contains?.(el))) continue;
                    const placeholder=clean(el.getAttribute('placeholder')||'');
                    const value=clean(el.value || (el.isContentEditable ? el.innerText : ''));
                    if(value && !placeholderLike(value,placeholder)) continue;
                    const ac=norm(el.getAttribute('autocomplete'));
                    const hint=norm([
                      nearbyText(el), el.name, el.id, ac,
                      el.getAttribute('aria-label'), placeholder,
                      el.getAttribute('data-testid'), el.getAttribute('data-qa'),
                      el.getAttribute('data-automation-id')
                    ].filter(Boolean).join(' '));
                    let semantic='';
                    if(/\blinkedin\b/.test(hint)
                       && /(url|profile|profil|link|linkedin)/.test(hint)) semantic='linkedin_url';
                    else if(ac==='postal-code'
                       || /\b(postal code|postcode|post code|zip code|zip|plz|postleitzahl|kod pocztowy)\b/.test(hint)) semantic='postal_code';
                    else if(ac==='street-address'
                       || ((/^address\b|\baddress\s*\*?$|\b(street address|address line 1|street and number|adres|adresse|indirizzo)\b/).test(hint)
                           && !/email address|e mail address|web address|website address/.test(hint))) semantic='street_address';
                    else if(ac==='address-level1'
                       || /\b(state|province|region)\b/.test(hint)) semantic='state';
                    else if(ac==='address-level2'
                       || /\b(city|town|miasto|stadt|ville|citta|ciudad)\b/.test(hint)) semantic='city';
                    else if(/\b(personal website|website url|portfolio url|portfolio|homepage|website)\b/.test(hint)
                       && !/\blinkedin\b/.test(hint)) semantic='website';
                    if(historyOwner(el) && ['street_address','postal_code','state','city'].includes(semantic)) continue;
                    if(!semantic || used.has(semantic)) continue;
                    el.setAttribute('data-eaa-profile-rescue',semantic);
                    used.add(semantic);
                    const requiresCommit = semantic==='city' && (
                      el.getAttribute('role')==='combobox'
                      || el.getAttribute('aria-haspopup')==='listbox'
                      || !!el.getAttribute('aria-controls')
                      || !!el.getAttribute('aria-owns')
                      || /autocomplete|typeahead|suggest/.test(hint)
                    );
                    out.push({semantic,hint:hint.slice(0,180),requiresCommit});
                  }
                  return out;
                }
                """,
                {"beforeTop": before_top, "beforeKey": before_key or ""},
            ) or []
        except Exception:
            return 0

        repaired = 0
        for item in rows:
            semantic = str(item.get("semantic") or "")
            value = str(values.get(semantic) or "")
            if not semantic or not value:
                continue
            # SmartRecruiters City is a committed autocomplete, not a text
            # box. Let the ordered combobox executor type, choose a real popup
            # option and verify framework state; direct fill+Tab is rejected by
            # the site and produces the spinner/"Value is required" loop.
            if semantic == "city" and bool(item.get("requiresCommit")):
                continue
            attempts = self._profile_identity_rescue_attempts.get(semantic, 0)
            if attempts >= 3:
                continue
            self._profile_identity_rescue_attempts[semantic] = attempts + 1
            try:
                loc = self._scope.locator(
                    f'[data-eaa-profile-rescue="{semantic}"]'
                ).first
                if not loc.count() or not loc.is_visible(timeout=300):
                    continue
                loc.fill(value, timeout=1200)
                try:
                    loc.press("Tab", timeout=450)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_rescue_profile_identity_fields")
                self.page.wait_for_timeout(60)
                current = str(loc.input_value(timeout=500) or "").strip()
                if current and normalize_text(current) == normalize_text(value):
                    repaired += 1
                    print(f"      [PROFILE-RESCUE] {semantic}: filled from profile")
            except Exception as exc:
                print(f"      [PROFILE-RESCUE] {semantic} failed: {type(exc).__name__}")
        return repaired

    def _resume_upload_persisted_anywhere(self, filename: str) -> bool:
        """Verify resume persistence from live DOM, never from a stale receipt."""
        wanted = Path(str(filename)).name.strip()
        if not wanted:
            return False
        # Playwright CSS locators pierce open shadow roots.  Keep the older JS
        # verification below for ordinary DOMs, but inspect native inputs this
        # way first so web-component ATSs are verified from their real FileList.
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in self.page.frames if frame is not self.page.main_frame)
        seen_scope_ids: set[int] = set()
        for scope in scopes:
            if id(scope) in seen_scope_ids:
                continue
            seen_scope_ids.add(id(scope))
            try:
                inputs = scope.locator('input[type="file"]')
                for index in range(min(inputs.count(), 40)):
                    inp = inputs.nth(index)
                    names = inp.evaluate(
                        "el => [...(el.files || [])].map(file => String(file.name || ''))"
                    ) or []
                    if any(Path(str(name)).name.casefold() == wanted.casefold() for name in names):
                        return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_resume_upload_persisted_anywhere")
            try:
                if bool(scope.evaluate(
                    r"""
                    filename => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const wanted=clean(filename);
                      for(const inp of document.querySelectorAll('input[type="file"]')){
                        if(inp.files?.length && [...inp.files].some(f=>clean(f.name)===wanted)) return true;
                      }
                      const body=clean(document.body?.innerText||'');
                      if(body.includes(wanted)) return true;
                      const dot=wanted.lastIndexOf('.');
                      const stem=dot>0 ? wanted.slice(0,dot) : wanted;
                      const ext=dot>0 ? wanted.slice(dot) : '';
                      if(stem.length>=10){
                        const prefix=stem.slice(0,6), suffix=stem.slice(-6);
                        if(body.includes(prefix) && body.includes(suffix)
                           && (!ext || body.includes(ext))) return true;
                      }
                      return false;
                    }
                    """,
                    wanted,
                )):
                    return True
            except Exception:
                continue
        return False

    def _attachment_review_step_visible(self, filename: str = "") -> bool:
        """Recognize a file-confirmation step after an upload changed the DOM.

        Some multi-step ATSs navigate immediately after ``set_input_files``.
        The native input then vanishes before the normal verifier can see its
        FileList, even though the next page shows a document preview, a
        file-specific Remove action and a forward action.  Those three live UI
        facts are stronger evidence than the stale missing input.

        This deliberately uses interaction semantics and multilingual action
        labels, not a hostname or JOIN-specific selector.
        """
        wanted = Path(str(filename)).name.strip()
        scopes: list[Scope] = [self.page]
        scopes.extend(
            frame for frame in self.page.frames
            if frame is not self.page.main_frame
        )
        seen_scope_ids: set[int] = set()
        for scope in scopes:
            if id(scope) in seen_scope_ids:
                continue
            seen_scope_ids.add(id(scope))
            try:
                if bool(scope.evaluate(
                    r"""
                    ({filename, FORWARD_WORDS}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                        return r.width>1 && r.height>1 && s.display!=='none'
                          && s.visibility!=='hidden' && s.opacity!=='0';
                      };
                      const text=el=>clean([
                        el.innerText, el.textContent, el.value,
                        el.getAttribute?.('aria-label'), el.getAttribute?.('title')
                      ].filter(Boolean).join(' '));
                      const interactive=[...document.querySelectorAll(
                        'button,a,[role="button"],input[type="button"],input[type="submit"]'
                      )].filter(visible);
                      const removeRx=/(remove|delete|discard|clear|detach|entfernen|löschen|loeschen|verwijderen|supprimer|retirer|rimuovi|elimina|eliminar|quitar|kaldır|kaldir|sil).{0,30}(file|document|datei|bestand|fichier|allegato|archivo|dosya)|(file|document|datei|bestand|fichier|allegato|archivo|dosya).{0,30}(remove|delete|entfernen|löschen|loeschen|verwijderen|supprimer|rimuovi|elimina|eliminar|quitar|kaldır|kaldir|sil)/i;
                      const forwardRx=new RegExp('^(?:' + FORWARD_WORDS + ')$', 'i');
                      const hasRemove=interactive.some(el=>removeRx.test(text(el)));
                      const hasForward=interactive.some(el=>forwardRx.test(text(el)));
                      if(!hasRemove || !hasForward) return false;

                      const wanted=clean(filename);
                      const body=clean(document.body?.innerText||'');
                      const filenameVisible=Boolean(wanted && body.includes(wanted));
                      const preview=[...document.querySelectorAll(
                        'iframe,embed,object,canvas,img,[aria-label],[title]'
                      )].some(el=>{
                        if(!visible(el)) return false;
                        const r=el.getBoundingClientRect();
                        if((el.tagName==='CANVAS'||el.tagName==='IFRAME'||
                            el.tagName==='EMBED'||el.tagName==='OBJECT') &&
                           r.width>120 && r.height>120) return true;
                        return /(pdf|document|file|resume|curriculum|cv|anschreiben|preview)/i.test(text(el));
                      });
                      return filenameVisible || preview;
                    }
                    """,
                    {"filename": wanted, "FORWARD_WORDS": forward_alternation()},
                )):
                    return True
            except Exception:
                continue
        return False

    def _file_step_transition_accepted(
        self,
        field: DetectedField,
        answer: str | Path,
    ) -> bool:
        """Accept an upload only when the old control left a proven next step."""
        if field.kind != "file" or self._file_error_is_blocking(field):
            return False
        slot = self._file_slot(field)
        if slot == "resume" and self._resume_required_error_visible():
            return False
        name = Path(str(answer)).name.strip()
        if not name:
            return False
        if self._resume_upload_persisted_anywhere(name):
            return True
        try:
            current_fields = self.extract_fields()
            if self._match_field(current_fields, field) is not None:
                return False
        except Exception as _obs_exc:
            # The review-page evidence below still has to pass; extraction
            # failure alone is never treated as upload success.
            obs.swallowed(_obs_exc, "_file_step_transition_accepted")
        return self._attachment_review_step_visible(name)

    @staticmethod
    def _shadow_control_info(locator: Locator) -> dict[str, Any]:
        """Return bounded semantic context for a locator inside open Shadow DOM."""
        try:
            return dict(locator.evaluate(
                r"""
                el => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const root=el.getRootNode?.() || document;
                  const own=[el.getAttribute('type'),el.getAttribute('autocomplete'),
                    el.getAttribute('name'),el.id,el.getAttribute('placeholder'),
                    el.getAttribute('aria-label'),el.getAttribute('title'),
                    el.getAttribute('data-testid'),el.getAttribute('data-qa')];
                  const labels=[];
                  if(el.id && root.querySelector){
                    try{
                      const lab=root.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      if(lab) labels.push(lab.innerText||lab.textContent||'');
                    }catch(_){}
                  }
                  const owner=el.closest?.('label');
                  if(owner) labels.push(owner.innerText||owner.textContent||'');
                  if(!labels.length && root.querySelectorAll){
                    try{
                      const r=el.getBoundingClientRect();
                      const nearby=[...root.querySelectorAll(
                        'label,legend,[class*="label" i],p,span'
                      )].slice(0,240).map(node=>{
                        const q=node.getBoundingClientRect();
                        const text=clean(node.innerText||node.textContent||'');
                        const above=r.top-q.bottom;
                        const overlapX=Math.min(r.right,q.right)-Math.max(r.left,q.left);
                        const centerY=Math.abs((r.top+r.bottom-q.top-q.bottom)/2);
                        const leftGap=r.left-q.right;
                        const sameRow=centerY<=26 && leftGap>=-12 && leftGap<=360;
                        const valid=text && text.length<=150
                          && (sameRow || (above>=-4 && above<=100 && overlapX>20));
                        return {text,valid,score:sameRow ? centerY*3+Math.abs(leftGap)
                          : 500+Math.abs(above)};
                      }).filter(item=>item.valid).sort((a,b)=>a.score-b.score);
                      if(nearby[0]) labels.push(nearby[0].text);
                    }catch(_){}
                  }
                  let context='';
                  let cur=el.parentElement;
                  for(let depth=0;cur && depth<4;depth++,cur=cur.parentElement){
                    const text=clean(cur.innerText||cur.textContent||'');
                    // Keep only the nearest bounded field wrapper. Combining
                    // every ancestor can leak an Email label into Full Name.
                    if(!context && text && text.length<320) context=text;
                  }
                  const ownText=clean(own.filter(Boolean).join(' '));
                  const labelText=clean(labels.filter(Boolean).join(' '));
                  return {
                    type:clean(el.getAttribute('type')).toLowerCase(),
                    autocomplete:clean(el.getAttribute('autocomplete')).toLowerCase(),
                    value:clean('value' in el ? el.value : el.innerText),
                    checked:Boolean(el.checked || el.getAttribute('aria-checked')==='true'),
                    own:ownText.slice(0,500),
                    label:labelText.slice(0,500),
                    context:context.slice(0,500),
                    hint:clean([ownText,labelText,context].filter(Boolean).join(' ')).slice(0,1200)
                  };
                }
                """
            ) or {})
        except Exception:
            return {}

    def _rescue_shadow_profile_fields(self) -> int:
        """Fill authoritative contact facts exposed only through web components.

        ``document.querySelectorAll`` does not cross an open ShadowRoot, whereas
        Playwright locators do.  This fallback deliberately owns only canonical
        profile facts and can therefore repair them without weakening the AI or
        guessing application-specific answers.
        """
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}
        first = str(personal.get("first_name") or "").strip()
        last = str(personal.get("last_name") or "").strip()
        values = {
            "first_name": first,
            "last_name": last,
            "full_name": str(personal.get("full_name") or "").strip()
            or " ".join(part for part in (first, last) if part),
            "email": str(personal.get("email") or "").strip(),
            "phone": str(personal.get("phone") or "").strip(),
        }
        phone_cc = re.sub(r"\D+", "", str(personal.get("phone_country_code") or "+90")) or "90"
        phone_digits = re.sub(r"\D+", "", values["phone"])
        if not any(values.values()):
            return 0

        repaired = 0
        claimed: set[str] = set()
        selector = (
            'input:not([type="hidden"]):not([type="file"]):not([type="password"]):'
            'not([type="checkbox"]):not([type="radio"]):not([type="submit"]):'
            'not([type="button"]),textarea'
        )
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in self.page.frames if frame is not self.page.main_frame)
        for scope in scopes:
            try:
                controls = scope.locator(selector)
                count = min(controls.count(), 350)
            except Exception:
                continue
            for index in range(count):
                loc = controls.nth(index)
                try:
                    if not loc.is_visible(timeout=120) or not loc.is_enabled(timeout=120):
                        continue
                except Exception:
                    continue
                info = self._shadow_control_info(loc)
                hint = normalize_text(" ".join(
                    str(info.get(key) or "") for key in ("own", "label", "context")
                ))
                input_type = normalize_text(str(info.get("type") or ""))
                autocomplete = normalize_text(str(info.get("autocomplete") or ""))
                semantic = ""
                if input_type == "email" or autocomplete == "email" or re.search(r"\b(e ?mail|email address|emailadresse)\b", hint):
                    semantic = "email"
                elif input_type == "tel" or autocomplete.startswith("tel") or re.search(r"\b(phone|telephone|mobile|telefon|gsm)\b", hint):
                    semantic = "phone"
                elif autocomplete == "given-name" or re.search(r"\b(first name|given name|firstname|vorname|prenom)\b", hint):
                    semantic = "first_name"
                elif autocomplete == "family-name" or re.search(r"\b(last name|surname|family name|lastname|nachname|cognome)\b", hint):
                    semantic = "last_name"
                elif autocomplete == "name" or re.search(r"\b(full name|applicant name|candidate name|your full name)\b", hint):
                    semantic = "full_name"
                if not semantic or semantic in claimed or not values.get(semantic):
                    continue
                claimed.add(semantic)
                current = str(info.get("value") or "").strip()
                current_digits = re.sub(r"\D+", "", current)
                dial_only = semantic == "phone" and bool(re.fullmatch(r"\+?\s*\d{1,4}", current))
                expected = values[semantic]
                # Strong profile-owned contacts may correct a wrong ATS default
                # (for example a demo email prefilled by the recruiting widget).
                mismatch = normalize_text(current) != normalize_text(expected)
                if semantic == "phone":
                    mismatch = len(current_digits) < 9 or (
                        phone_digits and not current_digits.endswith(phone_digits.lstrip("0"))
                    )
                if current and not dial_only and not mismatch:
                    continue
                attempt_key = f"shadow:{semantic}"
                attempts = self._core_contact_rescue_attempts.get(attempt_key, 0)
                if attempts >= 3:
                    continue
                self._core_contact_rescue_attempts[attempt_key] = attempts + 1
                fill_value = expected
                if semantic == "phone" and phone_digits:
                    subscriber = phone_digits.lstrip("0")
                    if subscriber.startswith(phone_cc) and len(subscriber) > 10:
                        subscriber = subscriber[len(phone_cc):].lstrip("0")
                    fill_value = f"+{phone_cc}{subscriber}"
                try:
                    loc.fill(fill_value, timeout=1_500)
                    try:
                        loc.press("Tab", timeout=500)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_rescue_shadow_profile_fields")
                    self.page.wait_for_timeout(70)
                    live = str(loc.input_value(timeout=500) or "").strip()
                    accepted = bool(live)
                    if semantic == "phone":
                        accepted = len(re.sub(r"\D+", "", live)) >= 9
                    else:
                        accepted = normalize_text(live) == normalize_text(fill_value)
                    if accepted:
                        repaired += 1
                        print(f"      [SHADOW-RESCUE] {semantic}: filled from profile")
                except Exception:
                    continue
        return repaired

    def _rescue_shadow_required_consent(self) -> int:
        """Check only explicit required Terms/Privacy consent in Shadow DOM."""
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in self.page.frames if frame is not self.page.main_frame)
        for scope in scopes:
            try:
                boxes = scope.locator('input[type="checkbox"], [role="checkbox"]')
                count = min(boxes.count(), 80)
            except Exception:
                continue
            for index in range(count):
                box = boxes.nth(index)
                try:
                    if not box.is_visible(timeout=120) or not box.is_enabled(timeout=120):
                        continue
                except Exception:
                    continue
                info = self._shadow_control_info(box)
                hint = normalize_text(str(info.get("hint") or ""))
                if not re.search(r"\b(i agree|agree to|accept|terms(?: and conditions)?|privacy policy|consent)\b", hint):
                    continue
                if bool(info.get("checked")):
                    return 0
                try:
                    box.click(timeout=1_200)
                    self.page.wait_for_timeout(80)
                    now = self._shadow_control_info(box)
                    if bool(now.get("checked")):
                        print("      [SHADOW-RESCUE] required terms/privacy consent checked")
                        return 1
                except Exception:
                    continue
        return 0

    def _rescue_shadow_resume_upload(self) -> int:
        """Upload CV through native or lazy controls inside open Shadow DOM."""
        resume = Path(str(self.files.resume))
        if not resume.exists() or not resume.is_file():
            return 0
        # A single unlabelled file input scores 50 below and would be filled
        # with the CV. On a step asking for another document that input is that
        # document's dropzone, not a CV slot the page forgot to label.
        if self._page_document_slot() not in ("", "resume"):
            return 0
        if self._resume_upload_persisted_anywhere(resume.name):
            self._file_upload_receipts["resume"] = resume.name
            return 0
        scopes: list[Scope] = [self.page]
        scopes.extend(frame for frame in self.page.frames if frame is not self.page.main_frame)

        def native_upload() -> bool:
            candidates: list[tuple[int, Locator]] = []
            for scope in scopes:
                try:
                    inputs = scope.locator('input[type="file"]')
                    count = min(inputs.count(), 40)
                except Exception:
                    continue
                for index in range(count):
                    inp = inputs.nth(index)
                    info = self._shadow_control_info(inp)
                    hint = normalize_text(str(info.get("hint") or ""))
                    if re.search(r"\b(cover letter|photo|certificate|diploma|transcript)\b", hint):
                        continue
                    score = 200 if re.search(r"\b(resume|curriculum vitae|cv|lebenslauf)\b", hint) else 0
                    if count == 1:
                        score += 50
                    candidates.append((score, inp))
            for score, inp in sorted(candidates, key=lambda item: item[0], reverse=True):
                if score <= 0 and len(candidates) > 1:
                    continue
                try:
                    accept = str(inp.get_attribute("accept") or "")
                    if accept and not self._file_allowed_by_accept(resume, accept):
                        continue
                    inp.set_input_files(str(resume), timeout=1_800)
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume.name):
                        return True
                except Exception:
                    continue
            return False

        if native_upload():
            self._file_upload_receipts["resume"] = resume.name
            print("      [SHADOW-RESCUE] resume: native upload verified")
            return 1

        for scope in scopes:
            try:
                controls = scope.locator(
                    'button,[role="button"],label,[role="combobox"],input:not([type="hidden"])'
                )
                count = min(controls.count(), 250)
            except Exception:
                continue
            for index in range(count):
                control = controls.nth(index)
                try:
                    if not control.is_visible(timeout=100) or not control.is_enabled(timeout=100):
                        continue
                except Exception:
                    continue
                info = self._shadow_control_info(control)
                hint = normalize_text(str(info.get("hint") or ""))
                if re.search(r"\b(cover letter|photo|certificate|diploma|transcript)\b", hint):
                    continue
                if not re.search(r"\b(resume|curriculum vitae|cv|lebenslauf)\b", hint):
                    continue
                if not re.search(r"\b(upload|choose|attach|attachment|browse|select the attachment|drag|drop)\b", hint):
                    continue
                chooser = None
                try:
                    with self.page.expect_file_chooser(timeout=850) as info_event:
                        control.click(force=True, timeout=850)
                    chooser = info_event.value
                except Exception:
                    try:
                        control.click(force=True, timeout=850)
                    except Exception:
                        continue
                try:
                    if chooser is not None:
                        chooser.set_files(str(resume))
                    else:
                        self.page.wait_for_timeout(120)
                        if not native_upload():
                            continue
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume.name):
                        self._file_upload_receipts["resume"] = resume.name
                        print("      [SHADOW-RESCUE] resume: custom upload verified")
                        return 1
                except Exception:
                    continue
        return 0

    def _resume_required_error_visible(self) -> bool:
        """Detect custom upload validation even without a native file input."""
        try:
            return bool(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>0 && r.height>0 && s.display!=='none' && s.visibility!=='hidden';
                  };
                  const rx=/(resume|curriculum vitae|\bcv\b).{0,50}(is )?(required|mandatory|wymagane|erforderlich|obligatoire)|(?:required|mandatory).{0,40}(resume|\bcv\b)/i;
                  return [...document.querySelectorAll('span,p,small,div,label')]
                    .some(el=>visible(el) && clean(el.innerText||el.textContent||'').length<180
                      && rx.test(clean(el.innerText||el.textContent||'')));
                }
                """
            ))
        except Exception:
            return False

    def _rescue_resume_upload_widgets(self) -> int:
        """Upload the primary CV through native OR custom/lazy upload widgets.

        Success is recorded only after persisted DOM evidence exists.  This
        prevents the previous "session receipt" false-positive where a failed
        set_files/click was remembered forever and the final form still showed
        "Resume is required".
        """
        resume = Path(str(self.files.resume))
        if not resume.exists() or not resume.is_file():
            return 0
        self._scope = self._select_scope()
        # ``inputs.length===1 && required`` below accepts an unlabelled input as
        # the CV slot. That inference only holds on a page that is not itself
        # dedicated to a different document.
        if self._page_document_slot() not in ("", "resume"):
            return 0
        resume_name = resume.name
        if self._resume_upload_persisted_anywhere(resume_name):
            self._file_upload_receipts["resume"] = resume_name
            return 0
        if self._resume_widget_rescue_attempts >= 3:
            return 0
        self._resume_widget_rescue_attempts += 1

        # First: native file inputs, even when visually hidden by a custom dropzone.
        try:
            tagged = self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).toLowerCase();
                  const resumeRx=/(resume|curriculum vitae|lebenslauf|özgeçmiş|ozgecmis|\bcv\b)/i;
                  const blockedRx=/(cover letter|motivation|photo|foto|certificate|diploma|transcript|portfolio sample)/i;
                  document.querySelectorAll('[data-eaa-v62-resume-input]').forEach(el=>el.removeAttribute('data-eaa-v62-resume-input'));
                  const inputs=[...document.querySelectorAll('input[type="file"]')];
                  let seq=0;
                  const out=[];
                  for(const el of inputs){
                    const parts=[el.name,el.id,el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('accept')];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      if(lab) parts.push(lab.innerText||lab.textContent||'');
                    }
                    let cur=el.parentElement;
                    for(let d=0;cur && d<4;d++,cur=cur.parentElement){
                      const text=clean(cur.innerText||cur.textContent||'');
                      if(text && text.length<900) parts.push(text);
                    }
                    const hint=clean(parts.join(' '));
                    if(blockedRx.test(hint)) continue;
                    const required=!!el.required || el.getAttribute('aria-required')==='true' || /\*/.test(hint);
                    const strong=resumeRx.test(hint);
                    if(!strong && !(inputs.length===1 && required)) continue;
                    const key=`n${seq++}`;
                    el.setAttribute('data-eaa-v62-resume-input',key);
                    out.push({key,accept:clean(el.getAttribute('accept')||''),hint:hint.slice(0,220)});
                  }
                  return out;
                }
                """
            ) or []
        except Exception:
            tagged = []

        for item in tagged:
            try:
                accept = str(item.get("accept") or "")
                if accept and not self._file_allowed_by_accept(resume, accept):
                    continue
                loc = self._scope.locator(
                    f'[data-eaa-v62-resume-input="{item.get("key")}"]'
                ).first
                if not loc.count():
                    continue
                loc.set_input_files(str(resume), timeout=2200)
                for _ in range(5):
                    self.page.wait_for_timeout(220)
                    if self._resume_upload_persisted_anywhere(resume_name):
                        self._file_upload_receipts["resume"] = resume_name
                        print("      [PROFILE-RESCUE] resume: native upload verified")
                        return 1
            except Exception:
                continue

        # Second: custom dropzones/buttons.  The clickable text itself may only
        # say "Click to upload" while the parent carries "Upload your resume".
        try:
            buttons = self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>8 && r.height>8 && s.display!=='none' && s.visibility!=='hidden';
                  };
                  const resumeRx=/(resume|curriculum vitae|lebenslauf|özgeçmiş|ozgecmis|\bcv\b)/i;
                  const uploadRx=/(upload|choose|attach|attachment|select the attachment|add file|browse|drag\s*&?\s*drop|click to upload)/i;
                  const blockedRx=/(cover letter|motivation|photo|foto|certificate|diploma|transcript)/i;
                  document.querySelectorAll('[data-eaa-v62-resume-button]').forEach(el=>el.removeAttribute('data-eaa-v62-resume-button'));
                  const candidates=[...document.querySelectorAll('button,[role="button"],label,[tabindex]')].filter(visible);
                  const out=[]; let seq=0;
                  for(const el of candidates){
                    const own=clean([el.innerText,el.textContent,el.getAttribute('aria-label'),el.getAttribute('title')].filter(Boolean).join(' '));
                    let context=own, cur=el.parentElement;
                    for(let d=0;cur && d<4;d++,cur=cur.parentElement){
                      const t=clean(cur.innerText||cur.textContent||'');
                      if(t && t.length<900){ context += ' ' + t; if(resumeRx.test(t)) break; }
                    }
                    if(blockedRx.test(context)) continue;
                    if(!resumeRx.test(context) || !uploadRx.test(context)) continue;
                    const key=`b${seq++}`;
                    el.setAttribute('data-eaa-v62-resume-button',key);
                    out.push({key,text:own.slice(0,180),context:context.slice(0,300)});
                    if(out.length>=4) break;
                  }
                  return out;
                }
                """
            ) or []
        except Exception:
            buttons = []

        for item in buttons:
            loc = self._scope.locator(
                f'[data-eaa-v62-resume-button="{item.get("key")}"]'
            ).first
            try:
                if not loc.count() or not loc.is_visible(timeout=300):
                    continue
                chooser = None
                try:
                    with self.page.expect_file_chooser(timeout=750) as info:
                        loc.click(force=True, timeout=750)
                    chooser = info.value
                except Exception:
                    try:
                        loc.click(force=True, timeout=750)
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_rescue_resume_upload_widgets")
                if chooser is not None:
                    chooser.set_files(str(resume))
                else:
                    self.page.wait_for_timeout(160)
                    # A lazy uploader may create the native input only after click.
                    inputs = self._scope.locator('input[type="file"]')
                    for j in range(min(inputs.count(), 30)):
                        inp = inputs.nth(j)
                        try:
                            accept = str(inp.get_attribute("accept") or "")
                            if accept and not self._file_allowed_by_accept(resume, accept):
                                continue
                            inp.set_input_files(str(resume), timeout=1500)
                            break
                        except Exception:
                            continue
                for _ in range(4):
                    self.page.wait_for_timeout(180)
                    if self._resume_upload_persisted_anywhere(resume_name):
                        self._file_upload_receipts["resume"] = resume_name
                        print("      [PROFILE-RESCUE] resume: custom upload verified")
                        return 1
            except Exception:
                continue
        return 0

    def repair_profile_backed_fields(self) -> int:
        """Bounded deterministic repair pass shared by fill + hard gates."""
        repaired = 0
        try:
            repaired += self._rescue_shadow_profile_fields()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        try:
            repaired += self._rescue_core_contact_fields()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        try:
            repaired += self._rescue_profile_identity_fields()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        try:
            repaired += self._rescue_resume_upload_widgets()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        try:
            repaired += self._rescue_shadow_resume_upload()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        try:
            repaired += self._rescue_shadow_required_consent()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "repair_profile_backed_fields")
        return repaired

    def _rescue_application_free_text_fields(self) -> int:
        """Fill blank long-form application questions straight from live DOM.

        This is the V61 root fix for ATS layouts where the visible question is
        NOT semantically attached to its textarea/contenteditable editor.  The
        generic extractor is intentionally conservative and can therefore miss
        the question or mark it optional.  A direct prepass is safer here:

        * only visible TEXTAREA / non-input contenteditable textboxes are scanned;
        * existing user/site text is never overwritten;
        * a nearby question/label is recovered from explicit ARIA/label links,
          ancestors and geometry;
        * the existing field-scoped AI resolver writes the answer using the same
          CV + career evidence context as every other AI field;
        * retries are bounded per recovered question.
        """
        if self.ai_field_resolver is None:
            return 0

        self._scope = self._select_scope()
        try:
            rows = self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>20 && r.height>20
                      && s.display!=='none' && s.visibility!=='hidden'
                      && Number(s.opacity||1)>0;
                  };
                  const controls=[...document.querySelectorAll(
                    'textarea,[contenteditable="true"],[role="textbox"]'
                  )].filter(el=>{
                    if(!visible(el)) return false;
                    if(el.tagName==='INPUT') return false;
                    if(el.disabled || el.readOnly || el.getAttribute('aria-disabled')==='true') return false;
                    return true;
                  });

                  const ownValue=el=>{
                    if(el.tagName==='TEXTAREA') return clean(el.value);
                    return clean(el.innerText || el.textContent || '');
                  };
                  const explicitLabel=el=>{
                    const parts=[];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      if(lab) parts.push(clean(lab.innerText||lab.textContent||''));
                    }
                    const labelled=clean(el.getAttribute('aria-labelledby'));
                    if(labelled){
                      for(const id of labelled.split(/\s+/)){
                        const node=document.getElementById(id);
                        if(node) parts.push(clean(node.innerText||node.textContent||''));
                      }
                    }
                    const aria=clean(el.getAttribute('aria-label'));
                    if(aria) parts.push(aria);
                    return clean(parts.join(' | '));
                  };
                  const cloneTextWithoutControls=root=>{
                    if(!root) return '';
                    try{
                      const clone=root.cloneNode(true);
                      clone.querySelectorAll(
                        'textarea,input,select,button,[role="button"],[contenteditable="true"],[role="textbox"]'
                      ).forEach(x=>x.remove());
                      return clean(clone.innerText||clone.textContent||'');
                    }catch(_){ return ''; }
                  };
                  const questionLike=text=>{
                    const t=clean(text);
                    if(t.length<10 || t.length>700) return false;
                    if(/[?]\s*\*?\s*$/.test(t)) return true;
                    if(/\*\s*$/.test(t) && t.split(' ').length>=4) return true;
                    return /^(tell|describe|explain|why|what|how|give|please describe|please explain|share|outline|provide|write|summarize|summarise)\b/i.test(t);
                  };
                  const recoverPrompt=el=>{
                    const explicit=explicitLabel(el);
                    if(questionLike(explicit)) return explicit;

                    // Walk from the editor outward.  The nearest ancestor whose
                    // text remains question-sized after removing form controls
                    // is normally the Recruitee/eRecruiter question wrapper.
                    let cur=el.parentElement;
                    for(let depth=0; cur && depth<7; depth++,cur=cur.parentElement){
                      const text=cloneTextWithoutControls(cur);
                      if(questionLike(text)) return text;
                      if(text.length>900) break;
                    }

                    // Geometry fallback for prompts rendered as a sibling above
                    // the editor with no semantic relation whatsoever.
                    try{
                      const r=el.getBoundingClientRect();
                      const candidates=[...document.querySelectorAll(
                        'label,legend,p,h1,h2,h3,h4,h5,h6,span,div'
                      )]
                        .filter(x=>x!==el && visible(x) && !x.contains(el))
                        .map(x=>({
                          t:clean(x.innerText||x.textContent||''),
                          q:x.getBoundingClientRect(),
                          x
                        }))
                        .filter(o=>{
                          if(!questionLike(o.t)) return false;
                          if(o.x.querySelector?.('textarea,input,select,[contenteditable="true"]')) return false;
                          const gap=r.top-o.q.bottom;
                          if(gap < -5 || gap > 140) return false;
                          const overlap=Math.min(r.right,o.q.right)-Math.max(r.left,o.q.left);
                          return overlap > Math.min(40,r.width*.15);
                        })
                        .sort((a,b)=>{
                          const ag=Math.abs(r.top-a.q.bottom), bg=Math.abs(r.top-b.q.bottom);
                          if(ag!==bg) return ag-bg;
                          return b.q.width-a.q.width;
                        });
                      if(candidates[0]) return candidates[0].t;
                    }catch(_){}
                    return explicit;
                  };

                  const requiredNear=(el,prompt)=>{
                    if(el.required || el.getAttribute('aria-required')==='true') return true;
                    if(/\*\s*$/.test(clean(prompt))) return true;
                    let cur=el.parentElement;
                    for(let depth=0;cur && depth<4;depth++,cur=cur.parentElement){
                      const txt=cloneTextWithoutControls(cur);
                      if(/\brequired\b|\bwymagane\b|\berforderlich\b|\bobligatoire\b/i.test(txt)) return true;
                      if(/\*\s*$/.test(txt) && txt.length<700) return true;
                    }
                    return false;
                  };

                  document.querySelectorAll('[data-eaa-free-text-rescue]').forEach(
                    el=>el.removeAttribute('data-eaa-free-text-rescue')
                  );
                  const out=[];
                  let seq=0;
                  for(const el of controls.slice(0,20)){
                    const value=ownValue(el);
                    const placeholder=clean(el.getAttribute('placeholder')||el.getAttribute('data-placeholder')||'');
                    // Never overwrite an existing answer.  Rich editors can
                    // expose their placeholder as innerText; treat exact match
                    // as empty rather than as an answered field.
                    if(value && (!placeholder || norm(value)!==norm(placeholder))) continue;
                    const prompt=clean(recoverPrompt(el)).replace(/\s*\*\s*$/,'').trim();
                    if(!questionLike(prompt)) continue;
                    const key=`v61-${seq++}`;
                    el.setAttribute('data-eaa-free-text-rescue',key);
                    const rect=el.getBoundingClientRect();
                    out.push({
                      key,
                      prompt:prompt.slice(0,650),
                      required:requiredNear(el,prompt),
                      context:cloneTextWithoutControls(el.parentElement).slice(0,1000),
                      top:rect.top
                    });
                  }
                  return out;
                }
                """
            ) or []
        except Exception:
            return 0

        if rows:
            print(f"      [FREE-TEXT-RESCUE] detected={len(rows)}")

        repaired = 0
        for index, row in enumerate(rows[:8]):
            prompt = re.sub(r"\s+", " ", str(row.get("prompt") or "")).strip()
            key = str(row.get("key") or "")
            if not prompt or not key:
                continue
            rescue_id = stable_hash(
                str(getattr(self._scope, "url", self.page.url) or ""),
                normalize_text(prompt),
                "v61-free-text",
            )
            if rescue_id in self._free_text_rescue_completed:
                continue
            attempts = self._free_text_rescue_attempts.get(rescue_id, 0)
            if attempts >= 2:
                continue

            # V108 COVER-LETTER FIREWALL, RESCUE SIDE.
            #
            # This rescue names a box by the nearest question-looking text. On
            # the captured LCKY form that neighbour was "Already working at LCKY
            # Group?", so the Cover letter box was answered with
            #     "No, I am not currently working at LCKY Group."
            # and would have been submitted as the applicant's cover letter.
            #
            # If the control's OWN surroundings say cover letter while the
            # recovered prompt says something else, the prompt belongs to a
            # different question and this box is not ours to fill.
            own_label = self._cover_letter_label_for_key(key)
            if own_label and not self._prompt_is_cover_letter(prompt):
                print(
                    f"      [COVER-LETTER-FIREWALL] free-text rescue reddedildi: "
                    f"kutu '{own_label[:40]}' ama soru '{prompt[:44]}'"
                )
                self._free_text_rescue_completed.add(rescue_id)
                continue

            self._free_text_rescue_attempts[rescue_id] = attempts + 1

            field = DetectedField(
                key=key,
                fingerprint=rescue_id,
                kind="textarea",
                label=prompt,
                options=[],
                required=bool(row.get("required", True)),
                value="",
                valid=True,
                error="",
                context_text=str(row.get("context") or prompt)[:1200],
                top=float(row.get("top") or 0.0),
                frame_url=str(getattr(self._scope, "url", self.page.url) or ""),
            )
            print(f"      [FREE-TEXT-RESCUE] AI -> {prompt[:160]}")
            try:
                answer = self.ai_field_resolver(field)
            except Exception as exc:
                print(
                    f"      [FREE-TEXT-RESCUE] AI error: "
                    f"{type(exc).__name__}: {exc}"
                )
                continue
            answer = str(answer or "").strip()
            if not answer:
                print("      [FREE-TEXT-RESCUE] AI empty answer; deferred")
                continue

            try:
                loc = self._scope.locator(
                    f'[data-eaa-free-text-rescue="{key}"]'
                ).first
                if not loc.count() or not loc.is_visible(timeout=350):
                    continue
                # Playwright .fill() supports textarea and contenteditable.
                # Keep a JS fallback for custom ProseMirror-like editors.
                try:
                    loc.fill(answer, timeout=1800)
                except Exception:
                    loc.evaluate(
                        r"""
                        (el, value) => {
                          if(el.tagName==='TEXTAREA' || 'value' in el){
                            el.value=value;
                          }else{
                            el.innerHTML='';
                            el.textContent=value;
                          }
                          el.dispatchEvent(new InputEvent('input',{bubbles:true,inputType:'insertText',data:value}));
                          el.dispatchEvent(new Event('change',{bubbles:true}));
                          el.dispatchEvent(new Event('blur',{bubbles:true}));
                        }
                        """,
                        answer,
                    )
                try:
                    loc.press("Tab", timeout=450)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_rescue_application_free_text_fields")
                self.page.wait_for_timeout(80)
                state = loc.evaluate(
                    r"""
                    el => ({
                      value:String(el.tagName==='TEXTAREA' ? el.value : (el.innerText||el.textContent||'')).trim(),
                      invalid:el.getAttribute('aria-invalid')==='true',
                      validation:(()=>{try{return el.validationMessage||''}catch(_){return ''}})()
                    })
                    """
                ) or {}
                current = str(state.get("value") or "").strip()
                if current and not bool(state.get("invalid")) and not str(state.get("validation") or "").strip():
                    repaired += 1
                    self._free_text_rescue_completed.add(rescue_id)
                    self._record_successful_operation(field, answer)
                    print(
                        f"      [FREE-TEXT-RESCUE] filled: "
                        f"{prompt[:110]} -> {answer[:100]}"
                    )
            except Exception as exc:
                print(
                    f"      [FREE-TEXT-RESCUE] fill failed: "
                    f"{type(exc).__name__}: {exc}"
                )
        return repaired

    def _live_applicant_phone_present(self) -> bool:
        """Verify the live composite applicant-phone widget as one unit."""
        self._scope = self._select_scope()
        try:
            return bool(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el)return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>0&&r.height>0&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const ownLabel=el=>{
                    const parts=[el.getAttribute?.('aria-label')||'',el.name||'',el.id||'',el.placeholder||''];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      if(lab)parts.unshift(lab.innerText||lab.textContent||'');
                    }
                    const owner=el.closest?.('label,fieldset,[role="group"],[class*="field" i],[class*="form-group" i]');
                    const lab=owner?.querySelector?.('label,legend,[class*="label" i]');
                    if(lab)parts.unshift(lab.innerText||lab.textContent||'');
                    return norm(parts.join(' '));
                  };
                  const phoneRx=/(^|\b)(phone|phone number|telephone|mobile|cell phone|gsm|telefon|telefonnummer|telefono|telephone portable)(\b|$)/i;
                  const nonPhone=/(address|street|city|state|province|postal|zip|first name|last name|email)/i;
                  const candidates=[...document.querySelectorAll('input:not([type="hidden"]),[role="textbox"]')]
                    .filter(el=>visible(el)&&!el.closest?.('footer,[role="contentinfo"]'))
                    .filter(el=>{
                      const hint=ownLabel(el);
                      return (String(el.type||'').toLowerCase()==='tel'||phoneRx.test(hint))&&!nonPhone.test(hint);
                    });
                  for(const el of candidates){
                    const digits=String(el.value||'').replace(/\D/g,'');
                    if(digits.length<10||digits.length>15)continue;
                    if(el.validity && !el.validity.valid)continue;
                    if(clean(el.validationMessage||''))continue;
                    let widget=el.parentElement;
                    for(let depth=0;widget&&depth<4;depth++,widget=widget.parentElement){
                      const dial=[...widget.querySelectorAll('select,[role="combobox"]')].filter(visible)
                        .find(x=>/(country|dial|calling|phone code|prefix)/i.test(ownLabel(x)));
                      if(!dial)continue;
                      const selected=clean(
                        dial.options?.[dial.selectedIndex]?.text
                        ||dial.value||dial.getAttribute?.('aria-valuetext')||dial.innerText||''
                      );
                      if(!/(\+\s*90\b|turkey|turkiye|türkiye)/i.test(selected))return false;
                      break;
                    }
                    return true;
                  }
                  return false;
                }
                """
            ))
        except Exception:
            return False

    def required_unanswered(self) -> list[DetectedField]:
        """Read-only required-field audit over the current live form map."""
        unresolved: list[DetectedField] = []
        # V92: validation does not write.  Earlier versions restarted the
        # contact/profile/resume rescue stack every time this audit ran.  A
        # harmless check could therefore rewrite a verified phone, trigger a
        # framework rerender, and make the next snapshot stale.  The ordered
        # filler already owns bounded rescue passes; this method only observes.
        fields = self.extract_fields()
        full_international_phone_present = self._live_applicant_phone_present()
        for candidate in fields:
            if candidate.kind in {"select", "combobox"}:
                continue
            hint = normalize_text(f"{candidate.label} {candidate.context_text[:240]}")
            if candidate.kind == "tel" or any(token in hint for token in (
                "phone", "mobile", "telephone", "telefon", "telefono", "teléfono"
            )):
                digits = self._phone_digits(candidate.value)
                if len(digits) >= 12 and digits.startswith("90") and self._field_effectively_answered(candidate):
                    full_international_phone_present = True
                    break

        for field in fields:
            if field.kind == "file":
                try:
                    expected_file = self._file_answer(field)
                except Exception:
                    expected_file = None
                if expected_file and (
                    self._file_evidence_present(field, expected_file)
                    or self._file_receipt_accepted(field, expected_file)
                ):
                    continue

            if self._is_phone_dial_field_runtime(field):
                # Dial-country is an implementation detail of the phone widget.
                # A selected +90 value is complete. If a composite widget stores
                # the full +90 number directly in its TEL input, the hidden dial
                # surrogate is also non-blocking.
                current = normalize_text(str(field.value or ""))
                if (
                    "+90" in str(field.value or "")
                    or any(token in current for token in ("turkey", "turkiye", "turquia"))
                    or full_international_phone_present
                ):
                    continue
            op_key = self._operation_key(field)
            expected = getattr(self, "_completed_operations", {}).get(op_key)
            if expected is not None:
                answered = self._operation_already_accepted(field, expected)
            else:
                answered = self._field_effectively_answered(field)
            if not answered and self._operation_key(field) == "phone:number":
                # A successful session receipt plus matching live domestic
                # format must survive the final audit.  This prevents CSOD-like
                # fields from being filled three times and then rejected even
                # though the browser accepted 05xx... without a dial selector.
                answered = self._operation_already_accepted(field)
            if not answered:
                # KRİTİK: bu son denetim, doldurucunun ÇOKTAN düzelttiği stale
                # çıkarım sorununa hâlâ maruzdu.
                #
                # extract_fields() React/Vue formlarında bayat olabiliyor:
                # kontrol tarayıcıda görünür biçimde dolu ama yeniden çıkarılan
                # anlık görüntü boş diyor. Doldurucu bu yüzden önce canlı
                # kontrolü okuyor (_live_control_state) ve doğru kararı
                # veriyordu — ama bu denetim hâlâ yalnızca çıkarıma bakıyordu.
                #
                # Sonuç: form tamamen doldurulmuş, ekranda dolu görünüyor,
                # doldurucu "duplicate operation suppressed" diyor, ve tam o
                # anda bu denetim "First Name, Last Name, Email hâlâ açık"
                # deyip işi manuel'e düşürüyordu. İki taraf artık AYNI
                # gerçeğe bakıyor.
                state = (
                    self._live_control_state(field)
                    if field.kind not in {
                        "select", "combobox", "radio", "checkbox",
                        "checkbox_group", "number",
                    }
                    else {}
                )
                if state:
                    live_value = str(state.get("value") or "").strip()
                    if (
                        live_value
                        and not self._looks_like_placeholder(live_value)
                        and bool(state.get("valid", True))
                        and not str(state.get("validationMessage") or "").strip()
                    ):
                        answered = True
                        if field.required:
                            print(
                                f"      ~ denetim: {field.label} canlı DOM'da "
                                f"dolu; bayat çıkarım yok sayıldı"
                            )
            has_error = bool(str(field.error or "").strip()) or not field.valid
            if not answered and (field.required or has_error):
                unresolved.append(field)
        return unresolved

    def application_coverage_issues(self) -> list[str]:
        """Return unanswered real application questions before Next/Submit.

        Native HTML ``required`` is not a complete application contract: many
        ATSs mark radio/select/long-text questions optional in DOM metadata but
        still expect the automation to answer them. V92 keeps those questions
        in a fail-closed ledger after a provider miss instead of silently
        treating the miss as permission to finish the application.
        """
        try:
            fields = self.extract_fields()
        except Exception:
            return []
        unresolved_ops = getattr(self, "_unresolved_question_operations", set())
        if not isinstance(unresolved_ops, set):
            unresolved_ops = set()
        problems: list[str] = []
        for field in fields:
            if self._is_explicit_blank_field(field):
                continue
            op_key = self._operation_key(field)
            expected = getattr(self, "_completed_operations", {}).get(op_key)
            if expected is not None:
                answered = self._operation_already_accepted(field, expected)
            else:
                answered = self._field_effectively_answered(field)
            if answered:
                unresolved_ops.discard(op_key)
                continue
            has_error = bool(str(field.error or "").strip()) or not field.valid
            unresolved_question = (
                op_key in unresolved_ops
                or (
                    self._optional_field_worth_ai(field)
                    and field.kind in {
                        "radio", "select", "combobox", "checkbox_group",
                        "textarea",
                    }
                    and bool(str(field.label or "").strip())
                )
            )
            # V107 OPTIONAL UPLOAD THE SITE CANNOT ACCEPT.
            #
            # The cover letters ship as .docx only, so an upload field declaring
            # accept=".pdf" rejects the file and the operation is deferred:
            #   ! Add File: alan atlandi (Dosya turu kabul edilmiyor: ....docx;
            #     accept=.pdf)
            # The field then still counted as an unanswered application question
            # and blocked the transition:
            #   Next/Submit bloke edildi; cevaplanmamis: Add File
            # ...on a field the form itself labels optional.
            #
            # An OPTIONAL upload we already tried and could not satisfy is not a
            # missing answer. Required uploads and fields with a real validation
            # error still block, so nothing is submitted half-finished.
            if (
                field.kind == "file"
                and not field.required
                and not has_error
                and op_key in getattr(self, "_deferred_operations", set())
            ):
                unresolved_ops.discard(op_key)
                continue
            if field.required or has_error or unresolved_question:
                problems.append(field.label or field.kind)
                # WHY a finished control is still called unanswered.
                #
                # Observed on Ashby: the tel input held +905301234566 -- the
                # profile number with the dial code the widget adds itself --
                # and the gate still demanded an AI repair pass for "Phone
                # Number". Without the live value and the receipt side by side
                # there is nothing to tell whether the value, the expected
                # answer or the validity flag disagreed. This line is only
                # reached for a control the gate already rejected, so it costs
                # nothing on a clean form.
                obs.event(
                    "form.coverage_gap",
                    label=str(field.label or "")[:120],
                    kind=str(field.kind or ""),
                    required=bool(field.required),
                    valid=bool(field.valid),
                    error=str(field.error or "")[:120],
                    value=str(field.value or "")[:80],
                    expected=str(expected if expected is not None else "")[:80],
                    unresolved=bool(unresolved_question),
                )
        self._unresolved_question_operations = unresolved_ops
        result: list[str] = []
        seen: set[str] = set()
        for value in problems:
            key = normalize_text(value)
            if key and key not in seen:
                seen.add(key)
                result.append(value)
        return result[:24]

    def validation_required_issues_all_scopes(self) -> list[str]:
        """Return explicit server/client required-field errors from every frame.

        Field extraction intentionally uses one selected scope, but a validation
        summary is often rendered in the top document while the actual controls
        live in a nested application container/frame.  Explicit server errors are
        authoritative and safe to merge across scopes; unlike blank-control scans
        they cannot create the old cross-scope false-positive contradiction.
        """
        self._check_cancelled()
        script = r"""
            () => {
              const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
              const visible=el=>{
                if(!el) return false;
                const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                return r.width>0 && r.height>0 && st.display!=='none'
                  && st.clip!=='rect(0px, 0px, 0px, 0px)'
                  && st.clipPath!=='inset(50%)'
                  && st.visibility!=='hidden' && Number(st.opacity||1)>0;
              };
              const applicationRoot=document.querySelector('[data-eaa-application-root="1"]');
              const inApplication=el=>{
                if(applicationRoot && !applicationRoot.contains(el)) return false;
                if(el.closest?.('footer,[role="contentinfo"]')) return false;
                const owner=el.closest?.('[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                return !owner || !!owner.closest?.('[data-eaa-application-root="1"]');
              };
              const req=/(missing entry for required field|this (?:info|field) is required|field is required|required field|please select|please choose|please enter|must be selected|must be accepted|cannot be blank|is mandatory|erforderlich|pflichtfeld|obligatoire|requerido|obbligatorio|verplicht|wymagane)/i;
              const instruction=/^please enter (?:your )?(?:contact information|details about your (?:work|education)|work and education history)\b/i;
              const ownsRequiredControl=el=>{
                const id=clean(el.id||'');
                if(id){
                  const described=[...document.querySelectorAll(
                    '[aria-describedby],[aria-errormessage]'
                  )].find(control=>clean(
                    `${control.getAttribute('aria-describedby')||''} ${control.getAttribute('aria-errormessage')||''}`
                  ).split(' ').includes(id));
                  if(described) return true;
                }
                const wrapper=el.closest?.(
                  '[class*="field" i],[class*="question" i],[class*="form-group" i],fieldset,[role="group"]'
                );
                if(!wrapper) return false;
                const controls=[...wrapper.querySelectorAll(
                  'input:not([type="hidden"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
                )].filter(visible);
                return controls.some(control=>
                  !!control.required
                  || control.getAttribute('aria-required')==='true'
                  || control.getAttribute('aria-invalid')==='true'
                  || (typeof control.checkValidity==='function' && !control.checkValidity())
                );
              };
              const out=[];
              const seen=new Set();
              const candidates=[...new Set([
                ...document.querySelectorAll('[role="alert"],[aria-live],[class*="error" i],[class*="invalid" i],[class*="feedback" i]'),
                ...[...document.querySelectorAll('p,span,small,div,li')].filter(el=>{
                  if(!visible(el)||!inApplication(el)) return false;
                  const t=clean(el.innerText||el.textContent||'');
                  if(!t || t.length>520 || !req.test(t)) return false;
                  if(el.querySelector?.('input,textarea,select,button')) return false;
                  return true;
                })
              ])];
              for(const el of candidates){
                if(!visible(el)||!inApplication(el)) continue;
                const text=clean(el.innerText||el.textContent||'');
                if(!text || !req.test(text)) continue;
                if(instruction.test(text)) continue;
                const explicit=/missing entry for required field\s*:/i.test(text);
                if(!explicit && !ownsRequiredControl(el)) continue;
                let label='';
                const m=text.match(/missing entry for required field\s*:\s*(.+)$/i);
                if(m && m[1]) label=clean(m[1]);
                if(!label){
                  const wrapper=el.closest?.('[class*="field" i],[class*="question" i],[class*="form-group" i],fieldset,[role="group"]');
                  label=clean(wrapper?.querySelector?.('label,legend,[class*="label" i]')?.innerText||'');
                }
                const value=(label||text).slice(0,420);
                const key=value.toLowerCase();
                if(value && !seen.has(key)){seen.add(key);out.push(value);}
              }
              return out.slice(0,40);
            }
        """
        values: list[str] = []
        scopes: list[Scope] = [self.page]
        try:
            scopes.extend([f for f in self.page.frames if f is not self.page.main_frame])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "validation_required_issues_all_scopes")
        for scope in scopes:
            try:
                rows = scope.evaluate(script) or []
                values.extend(str(x).strip() for x in rows if str(x).strip())
            except Exception:
                continue
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            key = normalize_text(value)
            if key and key not in seen:
                seen.add(key)
                result.append(value)
        return result[:40]

    def activate_validation_targets(self) -> int:
        """Scroll explicit validation-summary targets into view without clicking links.

        Ashby and similar ATSs render a top error summary whose field name is an
        anchor.  Scrolling/focusing the referenced control makes lazy/custom
        widgets observable to the normal ordered extractor and to Active AI.
        Standalone legal/privacy links are deliberately never activated here.
        """
        self._check_cancelled()
        script = r"""
            () => {
              const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
              const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
              const visible=el=>{
                if(!el) return false;
                const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden';
              };
              const req=/(missing entry for required field|this (?:info|field) is required|field is required|required field|please select|please choose|please enter|must be selected|cannot be blank|is mandatory)/i;
              let count=0;
              const nodes=[...document.querySelectorAll('[role="alert"],[aria-live],[class*="error" i],[class*="invalid" i],p,span,small,div,li')]
                .filter(el=>visible(el) && req.test(clean(el.innerText||el.textContent||'')));
              for(const node of nodes.slice(0,30)){
                const text=clean(node.innerText||node.textContent||'');
                let target=null;
                const hashLinks=node.querySelectorAll ? [...node.querySelectorAll('a[href^="#"]')] : [];
                const hashAnchor=hashLinks.find(visible);
                if(hashAnchor){
                  const href=hashAnchor.getAttribute('href')||'';
                  const id=href.slice(1);
                  if(id) target=document.getElementById(id);
                }
                let wanted='';
                const m=text.match(/missing entry for required field\s*:\s*(.+)$/i);
                if(m && m[1]) wanted=norm(m[1]);
                if(!target && wanted){
                  const labels=[...document.querySelectorAll('label,legend,[aria-label],[class*="label" i]')].filter(visible);
                  let best=null,bestScore=-1;
                  for(const lab of labels.slice(0,800)){
                    const t=norm(lab.innerText||lab.textContent||lab.getAttribute('aria-label')||'');
                    if(!t) continue;
                    let score=0;
                    if(t===wanted) score=100;
                    else if(wanted.includes(t) || t.includes(wanted)) score=70;
                    if(score>bestScore){best=lab;bestScore=score;}
                  }
                  if(best){
                    const forId=best.getAttribute?.('for')||'';
                    target=(forId && document.getElementById(forId))
                      || best.closest?.('fieldset,[role="group"],[class*="field" i],[class*="question" i],div')
                      || best;
                  }
                }
                if(target){
                  try{target.scrollIntoView({block:'center',inline:'nearest'});}catch(_){ }
                  try{target.focus?.({preventScroll:true});}catch(_){ }
                  count++;
                }
              }
              return count;
            }
        """
        total = 0
        scopes: list[Scope] = [self.page]
        try:
            scopes.extend([f for f in self.page.frames if f is not self.page.main_frame])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "activate_validation_targets")
        for scope in scopes:
            try:
                total += int(scope.evaluate(script) or 0)
            except Exception:
                continue
        return total

    def hard_required_dom_issues(self) -> list[str]:
        """Extractor-independent final safety gate.

        This deliberately scans the rendered DOM directly. It catches required
        custom radios/comboboxes/numeric inputs that a semantic extractor can
        miss. A final Submit must never be clicked while this returns issues.
        """
        self._check_cancelled()
        issues: list[str] = []
        # V92: a safety gate must never mutate the page.  The former repair
        # call restarted all profile/file rescues while merely checking the
        # form, causing duplicate writes, rerenders and cross-field leakage.
        # GenericATS owns the single bounded recovery pass when this read-only
        # scan reports a real blocker.
        # MİMARİ ÇELİŞKİ DÜZELTMESİ.
        #
        # Gate iki kapsamı (seçilen frame + ana sayfa) tarıyordu, oysa
        # extract_fields YALNIZCA _select_scope'un seçtiği tek kapsamı görüyor.
        # Sonuç garanti bir çelişkiydi: doldurucu bir alanı hiç görmüyor, gate
        # onu "hâlâ açık" diye raporluyor ve iş manuel'e düşüyordu. Logdaki
        # "AI audit sonrası hâlâ açık: First Name, Last Name, Email..."
        # satırlarının kaynağı tam olarak budur.
        #
        # İki taraf artık AYNI kapsamı görür. Diğer kapsamda gerçekten eksik
        # bir alan varsa sessizce yutulmaz: aşağıda ayrıca raporlanır.
        scopes: list[Scope] = [self._scope]

        for scope in scopes:
            try:
                found = scope.evaluate(
                    r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>0 && r.height>0
                          && st.clip!=='rect(0px, 0px, 0px, 0px)'
                          && st.clipPath!=='inset(50%)'
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const applicationRoot=document.querySelector('[data-eaa-application-root="1"]');
                      const inApplication=el=>{
                        if(applicationRoot && !applicationRoot.contains(el)) return false;
                        if(el.closest?.('footer,[role="contentinfo"]')) return false;
                        const owner=el.closest?.('[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                        return !owner || !!owner.closest?.('[data-eaa-application-root="1"]');
                      };
                      const placeholder=/^[-–—_: ]*(please )?(select|select one|choose one|choose|pick|enter manually|select an option|choose an option)[-–—_: ]*$/i;
                      const reqText=/(this field is required|field is required|required field|missing entry for required field|please select|required selection|must be selected|must be accepted|please choose|please enter|cannot be blank|is mandatory|pflichtfeld|erforderlich|obligatoire|requerido|obligatorio|verplicht|wymagane|obligatorisk)/i;
                      const instructionRx=/^please enter (?:your )?(?:contact information|details about your (?:work|education)|work and education history)\b/i;
                      const strongLegalRx=/(i\s+(?:have\s+)?(?:read|understand|agree|accept|consent)|i\s+confirm|i\s+acknowledge|agree\s+to\s+(?:the\s+)?(?:privacy|terms)|accept\s+(?:the\s+)?(?:privacy|terms)|consent\s+to\s+(?:the\s+)?processing|process(?:ing)?\s+of\s+my\s+personal\s+data|privacy policy|terms and conditions|terms of use|candidate privacy|recruitment privacy|ik\s+ga\s+akkoord|ik\s+heb.*(?:gelezen|begrepen)|akkoord\s+met.*privacy|privacy\s*beleid|algemene\s+voorwaarden|toestemming.*persoonsgegevens|verwerking.*persoonsgegevens)/i;
                      const marketingRx=/(newsletter|marketing|promotional|advertis|offers|job alerts|job notifications|email updates|receive emails|send me emails|email me|sms updates|text messages)/i;
                      const futureRx=/(talent pool|talent community|future positions|future job opportunities|other suitable positions|future roles|retain my cv|retain my resume)/i;

                      const labelFor=el=>{
                        const aria=clean(el.getAttribute?.('aria-label')||'');
                        if(aria) return aria;
                        const id=el.id;
                        if(id){
                          const lab=document.querySelector(`label[for="${CSS.escape(id)}"]`);
                          const t=clean(lab?.innerText||lab?.textContent||'');
                          if(t) return t;
                        }
                        const wrapper=el.closest?.(
                          'label,fieldset,[role="group"],[class*="field" i],'
                          +'[class*="question" i],[class*="form-group" i],'
                          +'[class*="input" i],div'
                        );
                        const t=clean(
                          wrapper?.querySelector?.('label,legend,[class*="label" i]')?.innerText
                          || wrapper?.querySelector?.('label,legend,[class*="label" i]')?.textContent
                          || ''
                        );
                        return t || clean(el.name||el.id||el.getAttribute?.('role')||'field');
                      };

                      const isCollectionEditor=el=>{
                        const wrapper=el.closest?.(
                          'label,fieldset,[role="group"],[class*="field" i],'
                          +'[class*="question" i],[class*="form-group" i],div'
                        );
                        const hint=norm([
                          labelFor(el),
                          el.getAttribute?.('placeholder')||'',
                          el.getAttribute?.('aria-label')||'',
                          el.getAttribute?.('data-automation-id')||'',
                          wrapper?.querySelector?.('h1,h2,h3,h4,label,legend')?.innerText||''
                        ].join(' '));
                        return /\b(type|search|find)\b.{0,30}\b(add|skills?|languages?|experience|education|certifications?|websites?)\b/.test(hint)
                          || /\btype to add\b/.test(hint)
                          || /\badd skills?\b/.test(hint);
                      };

                      const isRequired=el=>{
                        const localLabel=labelFor(el);
                        // A repeatable-collection search box is not itself the
                        // required answer. If the collection really is required,
                        // the validation-error scan below will surface that after
                        // Save/Continue. This prevents Workday "Type to Add Skills"
                        // from deadlocking an otherwise optional Experience page.
                        if(isCollectionEditor(el) && !/\*/.test(localLabel)) return false;
                        if(el.required) return true;
                        if(el.getAttribute?.('aria-required')==='true') return true;
                        const wrapper=el.closest?.(
                          'label,fieldset,[role="group"],[class*="field" i],'
                          +'[class*="question" i],[class*="form-group" i],div'
                        );
                        const text=clean(
                          wrapper?.querySelector?.('label,legend,[class*="label" i]')?.innerText
                          || wrapper?.querySelector?.('label,legend,[class*="label" i]')?.textContent
                          || wrapper?.innerText
                          || ''
                        );
                        if(/\*/.test(localLabel) || /\brequired\b/i.test(localLabel)) return true;
                        // Keep this gate consistent with extract_fields.requiredFor:
                        // a visual red star/Required marker in a SINGLE-control
                        // wrapper is authoritative even when the input lacks
                        // required/aria-required (micro1/Recruitee style).
                        try{
                          const wrapperControls=[...(wrapper?.querySelectorAll?.(
                            'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
                          )||[])];
                          if(wrapperControls.length<=1
                             && (/\*/.test(text) || /\b(required|wymagane|erforderlich|obligatoire|mandatory)\b/i.test(text))) return true;
                        }catch(_){}
                        // V111: the asterisk can be a ::after rule hung on a CSS
                        // module class (Ashby: `_required_f7cvd_91`), leaving no
                        // `*` in the text and no required/aria-required on the
                        // input. This gate is the last thing standing between an
                        // unanswered mandatory question and Submit, so it reads
                        // the same author marker extract_fields.requiredFor does.
                        try{
                          const requiredToken=/(^|[\s_-])required([\s_-]|$)/i;
                          const optionalToken=/(^|[\s_-])(optional|not[-_]?required)([\s_-]|$)/i;
                          const classMarked=node=>{
                            const tokens=String(node?.className||'');
                            return !!tokens && requiredToken.test(tokens) && !optionalToken.test(tokens);
                          };
                          // Scoped like the visual-star rule above: the marker
                          // speaks for a container's sole control, or for a
                          // choice group whose members are collectively the
                          // answer. Unscoped it made a rich-text editor's
                          // twelve toolbar controls mandatory.
                          const choiceMember=!!el.matches?.(
                            'input[type="radio"],input[type="checkbox"],[role="radio"],[role="checkbox"]'
                          );
                          const soleControl=[...(wrapper?.querySelectorAll?.(
                            'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
                          )||[])].length<=1;
                          if((choiceMember||soleControl)
                             && (classMarked(wrapper) || classMarked(wrapper?.querySelector?.('label,legend')))) return true;
                          // `wrapper` stops at the nearest div, which for a
                          // radio is the single OPTION row - the marker lives
                          // on the group heading one level up. Ask the question
                          // container directly, the way fieldContainer() does.
                          const groupRoot=el.closest?.(
                            'fieldset,[role="radiogroup"],[role="group"],'
                            +'[class*="fieldEntry" i],[class*="field-entry" i],'
                            +'[class*="form-field" i],[class*="question" i]'
                          );
                          if((choiceMember||soleControl)
                             && (classMarked(groupRoot) || classMarked(groupRoot?.querySelector?.('label,legend')))) return true;
                        }catch(_){}
                        const type=String(el.type||'').toLowerCase();
                        const role=String(el.getAttribute?.('role')||'').toLowerCase();
                        if((type==='checkbox'||role==='checkbox')
                          && strongLegalRx.test(text)
                          && !marketingRx.test(text)
                          && !futureRx.test(text)) return true;
                        return false;
                      };

                      const validationOwnsControl=el=>{
                        const id=clean(el.id||'');
                        if(id){
                          const linked=[...document.querySelectorAll('[aria-describedby],[aria-errormessage]')]
                            .find(control=>clean(
                              `${control.getAttribute('aria-describedby')||''} ${control.getAttribute('aria-errormessage')||''}`
                            ).split(' ').includes(id));
                          if(linked) return true;
                        }
                        const wrapper=el.closest?.(
                          '[class*="field" i],[class*="question" i],'
                          +'[class*="form-group" i],fieldset,[role="group"]'
                        );
                        if(!wrapper) return false;
                        const owned=[...wrapper.querySelectorAll(
                          'input:not([type="hidden"]),textarea,select,'
                          +'[role="combobox"],[role="radio"],[role="checkbox"]'
                        )].filter(visible);
                        return owned.some(control=>
                          isRequired(control)
                          || control.getAttribute?.('aria-invalid')==='true'
                          || (typeof control.checkValidity==='function' && !control.checkValidity())
                        );
                      };

                      const problems=[];
                      const controls=[...document.querySelectorAll(
                        'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
                        +'textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
                      )].filter(el=>visible(el)&&inApplication(el));

                      // Native/custom controls.
                      const seenRadioGroups=new Set();
                      for(const el of controls){
                        if(!isRequired(el)) continue;
                        const type=String(el.type||'').toLowerCase();
                        const role=String(el.getAttribute?.('role')||'').toLowerCase();
                        let label=labelFor(el);
                        let missing=false;

                        if(type==='radio' || role==='radio'){
                          const name=el.name;
                          let group=[];
                          if(name){
                            // One unanswered question, one issue. Reporting each
                            // option separately turned a single blank language
                            // question into "C2, C1, B2, B1, A" and pushed the
                            // real blockers out of the truncated gate message.
                            if(seenRadioGroups.has(name)) continue;
                            seenRadioGroups.add(name);
                            group=[...document.querySelectorAll(
                              `input[type="radio"][name="${CSS.escape(name)}"]`
                            )].filter(visible);
                          }else{
                            const wrapper=el.closest?.(
                              'fieldset,[role="radiogroup"],[role="group"],'
                              +'[class*="radio" i],[class*="question" i],div'
                            );
                            group=[...(wrapper?.querySelectorAll?.(
                              'input[type="radio"],[role="radio"]'
                            )||[])].filter(visible);
                          }
                          missing=!group.some(r=>
                            !!r.checked || r.getAttribute?.('aria-checked')==='true'
                          );
                        }else if(type==='checkbox' || role==='checkbox'){
                          missing=!(
                            !!el.checked
                            || el.getAttribute?.('aria-checked')==='true'
                            || ['checked','on','true'].includes(
                              norm(el.getAttribute?.('data-state')||'')
                            )
                          );
                        }else if(el.tagName==='SELECT'){
                          const opt=el.options?.[el.selectedIndex];
                          const text=clean(opt?.text||'');
                          const value=clean(el.value||'');
                          missing=!value || placeholder.test(text) || placeholder.test(value);
                        }else if(role==='combobox'){
                          let value=clean(
                            el.value
                            || el.getAttribute?.('aria-valuetext')
                            || el.getAttribute?.('data-value')
                            || ''
                          );
                          if(!value || placeholder.test(value)){
                            const ids=clean(`${el.getAttribute?.('aria-controls')||''} ${el.getAttribute?.('aria-owns')||''}`)
                              .split(' ').filter(Boolean);
                            for(const id of ids){
                              const owned=document.getElementById(id);
                              const selected=owned?.querySelector?.(
                                '[aria-selected="true"],[data-selected="true"],[data-state="checked"],[data-state="selected"]'
                              );
                              const text=clean(selected?.innerText||selected?.textContent||'');
                              if(text){ value=text; break; }
                            }
                          }
                          if(!value || placeholder.test(value)){
                            let owner=el;
                            for(let depth=0;owner&&depth<5;depth++,owner=owner.parentElement){
                              const selected=owner.querySelector?.(
                                '[class*="single-value" i],[class*="singleValue" i],'
                                +'[data-testid*="single-value" i],[class*="multi-value" i],'
                                +'[class*="multiValue" i],[data-testid*="multi-value" i],'
                                +'[data-selected="true"],[data-state="selected"],'
                                +'[data-state="checked"]'
                              );
                              const text=clean(selected?.innerText||selected?.textContent||'');
                              if(text){value=text;break;}
                            }
                          }
                          missing=!value || placeholder.test(value);
                        }else if(type==='file'){
                          // Persisted upload chips are handled by the semantic
                          // file ledger. Only a native file with a visible error
                          // is a hard DOM blocker here.
                          missing=false;
                        }else{
                          // Okuyucu _live_control_state ile aynı yetenekte
                          // olmalı. Sadece value/textContent okumak, Workday
                          // gibi custom widget'larda seçili değeri
                          // göremiyordu: doldurucu "dolu" diyor, gate "boş"
                          // diyordu ve ikisi asla anlaşamıyordu.
                          const value=clean(
                            el.value
                            || el.getAttribute?.('aria-valuetext')
                            || el.getAttribute?.('data-value')
                            || (el.isContentEditable ? el.innerText : '')
                            || el.textContent
                            || ''
                          );
                          missing=!value || placeholder.test(value);
                        }

                        // Tekrarlanabilir koleksiyon editörleri (Workday
                        // "Type to Add Skills", "Add Languages" vb.) arama
                        // kutusudur, cevabın kendisi değil. aria-required
                        // arama kutusuna miras kalabildiği için burada da
                        // dışlanmalı; aksi halde tamamen opsiyonel bir
                        // Experience sayfası submit'i sonsuza dek blokluyordu.
                        // Koleksiyon gerçekten zorunluysa yıldız veya alana
                        // özel doğrulama metni aşağıdaki taramada yakalanır.
                        if(missing && isCollectionEditor(el) && !/\*/.test(label)){
                          missing=false;
                        }
                        if(missing && (type==='radio' || role==='radio')){
                          const groupRoot=el.closest?.(
                            'fieldset,[role="radiogroup"],[role="group"],'
                            +'[class*="fieldEntry" i],[class*="field-entry" i],'
                            +'[class*="form-field" i],[class*="question" i]'
                          );
                          const heading=clean(
                            groupRoot?.querySelector?.('legend,label,[class*="label" i],[class*="title" i]')?.innerText || ''
                          );
                          if(heading) label=heading;
                        }
                        if(missing) problems.push(label || 'required field');
                      }

                      // Visible validation text catches required custom components
                      // that do not expose aria-required/native required at all.
                      const validationNodes=[...new Set([
                        ...document.querySelectorAll(
                          '[role="alert"],[aria-live],[class*="error" i],'
                          +'[class*="invalid" i],[class*="feedback" i]'
                        ),
                        // Many modern forms render plain red <p>/<span> text with
                        // no semantic error class. Scan only SHORT leaf-like
                        // nodes so ordinary privacy/job copy cannot become a blocker.
                        ...[...document.querySelectorAll('span,p,small,div')].filter(el=>{
                          const t=clean(el.innerText||el.textContent||'');
                          if(!visible(el) || !t || t.length>180 || !reqText.test(t)) return false;
                          if(el.querySelector?.('input,textarea,select,button,[role="button"]')) return false;
                          return true;
                        })
                      ])];
                      for(const el of validationNodes.filter(el=>visible(el)&&inApplication(el))){
                        const text=clean(el.innerText||el.textContent||'');
                        if(text && reqText.test(text)){
                          if(instructionRx.test(text)) continue;
                          // A permanent "(required)" decoration is not a
                          // validation message. Personio prints
                          // "(erforderlich)" inside the LABEL of every
                          // mandatory field, so a completely filled German
                          // application reported E-Mail, Telefon, Verfuegbar ab
                          // and Ort as blank and Submit was blocked on a
                          // finished form. Two things disqualify the text:
                          // it lives inside a label, or the field it belongs
                          // to already holds a value.
                          if(el.closest?.('label')) continue;
                          const decorated=el.closest?.(
                            '[class*="field" i],[class*="question" i],'
                            +'[class*="form-group" i],fieldset,div'
                          );
                          const owner=decorated?.querySelector?.(
                            'input:not([type="hidden"]),textarea,select'
                          );
                          if(owner && clean(owner.value||'')) continue;
                          const explicit=/missing entry for required field\s*:/i.test(text);
                          if(!explicit && !validationOwnsControl(el)) continue;
                          const wrapper=el.closest?.(
                            '[class*="field" i],[class*="question" i],'
                            +'[class*="form-group" i],fieldset,div'
                          );
                          const label=clean(
                            wrapper?.querySelector?.('label,legend,[class*="label" i]')?.innerText
                            || wrapper?.querySelector?.('label,legend,[class*="label" i]')?.textContent
                            || text
                          );
                          problems.push(label || text);
                        }
                      }

                      // Custom resume dropzones can exist before any native
                      // input[type=file] is created. Treat a required resume
                      // slot with no visible filename as a hard blocker so Next
                      // can never be clicked five times hoping server validation
                      // will eventually explain the problem.
                      const resumeRx=/(resume|curriculum vitae|lebenslauf|özgeçmiş|ozgecmis|\bcv\b)/i;
                      const uploadRx=/(upload|choose|attach|browse|drag\s*&?\s*drop|click to upload)/i;
                      const fileNameRx=/[^\s]+\.(pdf|docx?|rtf)\b/i;
                      // A FILENAME IS NOT ALWAYS TEXT.
                      //
                      // innerText never contains an input's value, and Infoniqa
                      // reads each attachment back into a text box beside its
                      // "SELECT..." button. A page with the photo, the covering
                      // letter and the CV all attached therefore looked empty
                      // here and blocked its own SEND APPLICATION -- twice, with
                      // the finished form on screen. A native file input holding
                      // a file is the same proof, and unambiguous.
                      const attachedWithin=node=>{
                        if(!node || !node.querySelectorAll) return false;
                        for(const input of node.querySelectorAll('input')){
                          if(input.type==='file' && input.files && input.files.length) return true;
                          if(fileNameRx.test(clean(input.value||''))) return true;
                        }
                        return false;
                      };
                      for(const el of [...document.querySelectorAll('button,[role="button"],label,[tabindex]')].filter(el=>visible(el)&&inApplication(el))){
                        let wrapper=el.parentElement, context=clean(el.innerText||el.textContent||'');
                        let attached=false;
                        for(let d=0;wrapper && d<4;d++,wrapper=wrapper.parentElement){
                          const t=clean(wrapper.innerText||wrapper.textContent||'');
                          if(t && t.length<900) context += ' ' + t;
                          if(attachedWithin(wrapper)){ attached=true; break; }
                          if(resumeRx.test(t)) break;
                        }
                        if(attached) continue;
                        if(!resumeRx.test(context) || !uploadRx.test(context)) continue;
                        if(fileNameRx.test(context)) continue;
                        if(/\*/.test(context) || reqText.test(context)) problems.push('CV / Resume');
                      }
                      return [...new Set(problems)].slice(0,40);
                    }
                    """
                ) or []
                issues.extend(str(x) for x in found if str(x).strip())
            except Exception:
                continue

        # Session file receipts are authoritative for accepted uploads, but an
        # extractor-visible required file without a receipt remains a blocker.
        try:
            for field in self.extract_fields():
                if field.kind != "file" or not field.required:
                    continue
                expected = self._file_answer(field)
                if expected and (
                    self._file_evidence_present(field, expected)
                    or self._file_receipt_accepted(field, expected)
                ):
                    continue
                if expected:
                    issues.append(field.label or self._file_slot(field))
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "hard_required_dom_issues")

        # V68: explicit server/client validation summaries may be rendered
        # outside the selected form scope (top document vs iframe/container).
        # They are authoritative and must interrupt submit/retry immediately.
        try:
            issues.extend(self.validation_required_issues_all_scopes())
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "hard_required_dom_issues")

        # Frameworks can leave a stale "Phone is required" summary mounted
        # after the controlled input has accepted its value. Trust the same live
        # composite-widget proof used by required_unanswered(), but only suppress
        # phone-specific messages; unrelated validation remains authoritative.
        if self._live_applicant_phone_present():
            phone_issue = re.compile(
                r"\b(phone|phone number|telephone|mobile|cell phone|gsm|"
                r"telefon|telefonnummer|telefono|teléfono)\b",
                re.I,
            )
            issues = [value for value in issues if not phone_issue.search(str(value or ""))]

        result: list[str] = []
        seen: set[str] = set()
        for value in issues:
            key = normalize_text(value)
            if key and key not in seen:
                seen.add(key)
                result.append(value)
        return result[:20]

    def _refresh_shadow_field_cache(
        self, control_count: int
    ) -> list[DetectedField] | None:
        cached = list(getattr(self, "_shadow_field_cache", []) or [])
        if not cached:
            return None
        current_url = str(getattr(self._scope, "url", self.page.url) or "")
        if (
            current_url != str(getattr(self, "_shadow_field_cache_url", "") or "")
            or control_count != int(getattr(self, "_shadow_field_cache_control_count", -1))
        ):
            return None
        refreshed: list[DetectedField] = []
        for field in cached:
            try:
                loc = self._scope.locator(
                    f'[data-eaa-field="{field.key}"]'
                ).first
                if not loc.count() or not loc.is_visible(timeout=80):
                    return None
                state = dict(loc.evaluate(
                    r"""
                    el => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const type=String(el.getAttribute?.('type')||'').toLowerCase();
                      const role=String(el.getAttribute?.('role')||'').toLowerCase();
                      let value=clean(el.value||el.getAttribute?.('aria-valuetext')||el.getAttribute?.('data-value')||'');
                      if(type==='checkbox'||role==='checkbox') value=(el.checked||el.getAttribute?.('aria-checked')==='true')?'Yes':'No';
                      if(type==='file' && el.files?.length) value=[...el.files].map(f=>f.name).join(', ');
                      let valid=true; try{valid=typeof el.checkValidity==='function'?el.checkValidity():el.getAttribute?.('aria-invalid')!=='true';}catch(_){}
                      return {value,valid,error:valid?'':clean(el.validationMessage||'')};
                    }
                    """
                ) or {})
                box = loc.bounding_box() or {}
            except Exception:
                return None
            refreshed.append(replace(
                field,
                value=str(state.get("value") or ""),
                valid=bool(state.get("valid", True)),
                error=str(state.get("error") or ""),
                top=float(box.get("y", field.top) or field.top or 0.0),
            ))
        self._shadow_field_cache = refreshed
        self._shadow_field_cache_hits = int(
            getattr(self, "_shadow_field_cache_hits", 0)
        ) + 1
        if self._shadow_field_cache_hits == 1:
            print(f"      [FIELD-MAP] shadow inventory reused fields={len(refreshed)}")
        return list(refreshed)

    def _extract_shadow_fields(self) -> list[DetectedField]:
        """Expose open-ShadowRoot controls to the normal ordered field queue.

        The main extractor intentionally uses one in-page JS pass for speed,
        but ``document.querySelectorAll`` cannot cross a ShadowRoot. Playwright
        CSS locators can.  Only controls not already tagged by the main pass are
        added here; they receive the same temporary ``data-eaa-field`` contract
        used by every existing fill/verify method and AI form manifest.
        """
        selector = (
            'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
            'textarea,select,[role="combobox"],[role="checkbox"]'
        )
        try:
            controls = self._scope.locator(selector)
            count = min(controls.count(), 350)
        except Exception:
            return []

        cached = self._refresh_shadow_field_cache(count)
        if cached is not None:
            return cached

        result: list[DetectedField] = []
        used_shadow_keys: set[str] = set()
        try:
            used_shadow_keys.update(
                str(value)
                for value in (
                    self._scope.locator('[data-eaa-field^="s"]').evaluate_all(
                        "els => els.map(el => el.getAttribute('data-eaa-field') || '')"
                    )
                    or []
                )
                if str(value)
            )
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_extract_shadow_fields")

        # ONE round trip for the whole triage, not three per control.
        #
        # This loop used to ask Playwright, for EVERY control on the page,
        # three separate questions: are you inside an open shadow root, are
        # you visible, what is your key. Pages with no shadow DOM at all --
        # which is nearly all of them -- paid 3 x N round trips to be told
        # "no" N times, on every one of the 37 call sites of extract_fields.
        # Measured in live runs as ~1.5 s of unexplained wall clock after each
        # dom.extract_fields.browser record, against a browser script that
        # itself costs 30 ms.
        #
        # Visibility is deliberately the same rule Playwright applies: a
        # non-empty box that is not visibility:hidden.
        try:
            triage = list(controls.evaluate_all(
                r"""
                els => els.slice(0, 350).map(el => {
                  const root = el.getRootNode?.();
                  if (!(root && root.nodeType === 11 && root.host)) return null;
                  const rect = el.getBoundingClientRect();
                  if (!(rect.width > 0 && rect.height > 0)) return null;
                  if (getComputedStyle(el).visibility === 'hidden') return null;
                  return String(el.getAttribute('data-eaa-field') || '');
                })
                """
            ) or [])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_extract_shadow_fields")
            triage = []

        for index, existing in enumerate(triage[:count]):
            # null means "not a visible open-shadow control"; "" means it is
            # one and carries no key yet.
            if existing is None:
                continue
            existing = str(existing)
            # e* keys were emitted by the ordinary DOM extractor. s* keys are
            # our previous render's shadow tags and must be returned again.
            if existing and not existing.startswith("s"):
                continue
            loc = controls.nth(index)
            info = self._shadow_control_info(loc)
            hint = str(info.get("hint") or "").strip()
            label = str(info.get("label") or info.get("context") or info.get("own") or "").strip()
            label = self._clean_label(label[:500])
            try:
                meta = dict(loc.evaluate(
                    r"""
                    el => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const tag=String(el.tagName||'').toLowerCase();
                      const type=String(el.getAttribute?.('type')||'').toLowerCase();
                      const role=String(el.getAttribute?.('role')||'').toLowerCase();
                      let kind='text';
                      if(tag==='textarea') kind='textarea';
                      else if(tag==='select') kind='select';
                      else if(role==='combobox') kind='combobox';
                      else if(role==='checkbox'||type==='checkbox') kind='checkbox';
                      else if(['email','tel','url','password','number','date','file'].includes(type)) kind=type;
                      const options=tag==='select'
                        ? [...el.options].map(o=>clean(o.text||o.label||o.value)).filter(Boolean)
                        : [];
                      let value=clean(el.value||el.getAttribute?.('aria-valuetext')||el.getAttribute?.('data-value')||'');
                      if(kind==='checkbox') value=(el.checked||el.getAttribute?.('aria-checked')==='true')?'Yes':'No';
                      if(kind==='file' && el.files?.length) value=[...el.files].map(f=>f.name).join(', ');
                      let valid=true;
                      try{ valid=typeof el.checkValidity==='function' ? el.checkValidity() : el.getAttribute?.('aria-invalid')!=='true'; }catch(_){}
                      return {
                        kind,options,value,valid,
                        required:Boolean(el.required || el.getAttribute?.('aria-required')==='true'),
                        name:clean(el.name||el.id||el.getAttribute?.('autocomplete')||''),
                      };
                    }
                    """
                ) or {})
                box = loc.bounding_box() or {}
            except Exception:
                continue
            required = bool(meta.get("required")) or bool(
                re.search(r"\*|\brequired\b", f"{label} {hint}", re.I)
            )
            kind = str(meta.get("kind") or "text")
            if not label:
                if not required:
                    continue
                label = f"Unlabeled required field ({kind})"
            key = existing or f"s{index}"
            if not existing and key in used_shadow_keys:
                key = f"s-new-{index}-{len(result)}"
            used_shadow_keys.add(key)
            try:
                loc.evaluate("(el,key)=>el.setAttribute('data-eaa-field',key)", key)
            except Exception:
                continue
            fingerprint = stable_hash(
                str(getattr(self._scope, "url", self.page.url) or ""),
                normalize_text(str(meta.get("name") or "")),
                normalize_text(label),
                kind,
                "shadow-playwright",
            )
            result.append(DetectedField(
                key=key,
                fingerprint=fingerprint,
                kind=kind,  # type: ignore[arg-type]
                label=label,
                options=[str(item) for item in meta.get("options", []) if str(item).strip()],
                required=required,
                value=str(meta.get("value") or ""),
                valid=bool(meta.get("valid", True)),
                error="" if bool(meta.get("valid", True)) else "invalid value",
                context_text=hint[:1400],
                top=float(box.get("y", 0.0) or 0.0),
                frame_url=str(getattr(self._scope, "url", self.page.url) or ""),
            ))
        if result:
            print(f"      [SHADOW-OBSERVE] fields={len(result)}")
            self._shadow_field_cache = list(result)
            self._shadow_field_cache_url = str(
                getattr(self._scope, "url", self.page.url) or ""
            )
            self._shadow_field_cache_control_count = count
            self._shadow_field_cache_hits = 0
        else:
            self._shadow_field_cache = []
            self._shadow_field_cache_url = str(
                getattr(self._scope, "url", self.page.url) or ""
            )
            self._shadow_field_cache_control_count = count
        return result

    #: JS to install a mutation counter once per document. The attribute filter
    #: deliberately omits our own data-eaa-* tags, so extraction cannot
    #: invalidate its own cache.
    _DOM_SIGNATURE_JS = r"""
        () => {
          if (window.__eaaMutations === undefined) {
            window.__eaaMutations = 0;
            try {
              new MutationObserver(records => {
                window.__eaaMutations += records.length;
              }).observe(document.documentElement, {
                childList: true, subtree: true, characterData: true,
                attributes: true,
                attributeFilter: ['value', 'disabled', 'aria-invalid', 'hidden',
                                  'style', 'class', 'required', 'aria-expanded',
                                  'selected', 'checked', 'aria-checked'],
              });
            } catch (e) { window.__eaaMutations = -1; }
          }
          // Values must be part of the signature. React writes a control's
          // value as a PROPERTY, which fires no attribute mutation, so a
          // counter alone would happily serve a cached "this field is empty"
          // after the engine had just filled it. A digest of the live values
          // is the only honest way to notice.
          let digest = 0;
          const controls = document.querySelectorAll('input,select,textarea');
          for (let i = 0; i < controls.length; i++) {
            const el = controls[i];
            const state = (el.value || '') + '|' + (el.checked ? 1 : 0)
              + '|' + (el.selectedIndex === undefined ? '' : el.selectedIndex)
              + '|' + (el.getAttribute('aria-invalid') || '');
            for (let k = 0; k < state.length; k++) {
              digest = (digest * 31 + state.charCodeAt(k)) | 0;
            }
            digest = (digest * 131 + i) | 0;
          }
          return [String(location.href), window.__eaaMutations,
                  controls.length
                    + document.querySelectorAll('button').length,
                  digest];
        }
    """

    def _dom_signature(self) -> tuple | None:
        """Cheap fingerprint of the live form. None means "cannot tell"."""
        try:
            value = self._scope.evaluate(self._DOM_SIGNATURE_JS)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(value, list) or len(value) != 4:
            return None
        # -1 means the observer could not be installed; never cache blind.
        if value[1] == -1:
            return None
        return tuple(value)

    @staticmethod
    def _copy_field(field: DetectedField) -> DetectedField:
        """Independent copy so a caller's writes never reach the cache."""
        clone = copy.copy(field)
        clone.options = list(field.options or [])
        return clone

    def extract_fields(self) -> list[DetectedField]:
        self._scope = self._select_scope()

        # Extraction is the single most expensive operation in the engine
        # (measured: 113 ms per call against a live capture) and it is invoked
        # from 37 places - several of them inside the per-field loop, on a DOM
        # that has not changed between them. The signature read below costs
        # 5 ms, so a hit saves over a hundred milliseconds every time.
        #
        # Only the raw browser rows are cached. The Python pass below still
        # runs, so callers keep getting fresh DetectedField objects and any
        # caller that mutates one cannot leak that into the next call.
        # Profiled against a live capture: one extraction costs ~340 ms, of
        # which the browser script is ~113 ms and the rest is 44 further
        # per-element round trips made by the repair pass below. Caching only
        # the raw rows saved a third of it; the finished list has to be cached
        # for the saving to be worth having.
        #
        # Copies are handed out, never the cached objects. Callers routinely
        # write to .value/.valid/.error, and today every call builds fresh
        # objects - copies keep that contract exactly.
        signature = self._dom_signature()
        # Published for _page_document_slot, which must not pay for a signature
        # of its own on every call but still has to notice a step transition
        # that leaves the URL untouched.
        self._last_dom_signature = signature
        cached = getattr(self, "_extract_cache", None)
        if signature is not None and cached is not None and cached[0] == signature:
            return [self._copy_field(item) for item in cached[1]]

        # The comments above claim 113 ms for the browser script and ~340 ms
        # for the whole extraction. Those numbers were written by hand and
        # never measured in production; this makes them checkable with
        # `python tools/logs.py slow`.
        with obs.timed("dom.extract_fields.browser", warn_ms=250):
            rows = self._scope.evaluate(
                _browser_script("extract_fields.js")
            )

        result: list[DetectedField] = []
        semantic_occurrences: dict[tuple[str, str, str], int] = {}
        # Only upload controls consult it, and reading it costs a DOM pass on
        # the first call for a URL, so do not pay for a form without one.
        page_slot = (
            self._page_document_slot()
            if any(str(row.get("kind", "")) == "file" for row in rows)
            else ""
        )
        for index, row in enumerate(rows):
            required = bool(row.get("required"))
            context = str(row.get("context_text", ""))
            kind = str(row.get("kind", "text"))
            semantic_hint = str(row.get("semantic_hint", ""))
            label = self._repair_extracted_label(
                self._clean_label(str(row.get("label", ""))),
                kind=kind,
                semantic_hint=semantic_hint,
                context=context,
                error=str(row.get("error", "")),
                page_slot=page_slot,
            )
            if not label:
                # V60: free-text application questions must survive even when an
                # ATS does not wire the visible prompt to the textarea via
                # <label for>, aria-labelledby or required=. Recruitee/rich-text
                # editors commonly render a paragraph + red asterisk above a
                # bare textarea/contenteditable node. Older code dropped the
                # control here when ``required`` was not reflected in the DOM,
                # so the AI never saw the question at all.
                provisional = DetectedField(
                    key=str(row.get("key", "")),
                    fingerprint="",
                    kind=str(row.get("kind", "text")),  # type: ignore[arg-type]
                    label="",
                    options=[str(item) for item in row.get("options", []) if str(item).strip()],
                    required=required,
                    value=str(row.get("value", "")),
                    valid=bool(row.get("valid", True)),
                    error=str(row.get("error", "")),
                    context_text=context,
                    top=float(row.get("top", 0)),
                    frame_url=getattr(self._scope, "url", self.page.url),
                )
                label = self._context_question_label(provisional)
                if not label and kind == "textarea":
                    # Keep the field in the semantic queue. The field-scoped AI
                    # also receives context_text and can still answer a prompt
                    # recovered from surrounding form text.
                    label = "Application free-text question"
                elif not label and not required:
                    continue
                elif not label:
                    label = f"Unlabeled required field ({row.get('kind', 'field')})"
            identity = str(row.get("identity", ""))
            kind_key = str(row.get("kind", ""))
            # Global DOM index changes whenever Workday/React inserts a helper
            # node or validation message.  Distinguish duplicate logical
            # labels by their occurrence *within the same semantic identity*
            # instead, so unrelated DOM churn cannot create a new field.
            occurrence_key = (normalize_text(identity), normalize_text(label), kind_key)
            occurrence = semantic_occurrences.get(occurrence_key, 0)
            semantic_occurrences[occurrence_key] = occurrence + 1
            fingerprint = stable_hash(identity, label, kind_key, str(occurrence))
            result.append(
                DetectedField(
                    key=str(row.get("key", "")),
                    fingerprint=fingerprint,
                    kind=str(row.get("kind", "text")),  # type: ignore[arg-type]
                    label=label,
                    options=[str(item) for item in row.get("options", []) if str(item).strip()],
                    required=required,
                    value=str(row.get("value", "")),
                    valid=bool(row.get("valid", True)),
                    error=str(row.get("error", "")),
                    context_text=context,
                    top=float(row.get("top", 0)),
                    frame_url=getattr(self._scope, "url", self.page.url),
                    dom_id=str(row.get("dom_id", "") or "")[:160],
                    accept=str(row.get("accept", "") or "")[:400],
                )
            )
        # Merge controls inside open Shadow DOM into the same ordered field
        # queue. This also makes them visible to the compact AI form manifest;
        # AI strength is preserved without sending raw page HTML/screenshots.
        #
        # Timed separately from the browser script above. The script was the
        # only measured half, so `tools/logs.py slow` reported 30 ms for an
        # extraction whose real cost was over a second of Playwright round
        # trips spent here.
        with obs.timed("dom.extract_fields.shadow", warn_ms=250):
            result.extend(self._extract_shadow_fields())
        result.sort(key=lambda field: float(field.top or 0.0))
        with obs.timed("dom.extract_fields.repair", warn_ms=250):
            result = self._repair_name_pair_semantics(result)
            result = self._repair_option_semantics(result)
            final = self._apply_persisted_file_evidence(result)
        if signature is not None:
            # Re-read the signature AFTER extraction: tagging nodes is itself a
            # DOM write, so the post-extraction state is what the next call is
            # compared against.
            self._extract_cache = (self._dom_signature(), final)
        return [self._copy_field(item) for item in final]

    @staticmethod
    def _repair_name_pair_semantics(
        fields: list[DetectedField],
    ) -> list[DetectedField]:
        """Disambiguate legacy forms that label first-name simply ``Name``.

        If a separate Last Name/Surname field exists and there is no explicit
        First Name field, a preceding generic Name/Full Name control is almost
        certainly the given-name field.  This prevents ``Yigit Tuncay`` from
        being written into ``Name*`` beside a separate ``Last name*``.
        """
        if not fields:
            return fields

        def n(field: DetectedField) -> str:
            return normalize_text(field.label)

        first_markers = {
            "first name", "given name", "forename", "vorname", "prenom",
            "nombre de pila", "nome proprio",
        }
        last_markers = {
            "last name", "surname", "family name", "nachname", "apellido",
            "apellidos", "cognome", "nom de famille",
        }
        generic_markers = {
            "name", "full name", "your name", "applicant name", "candidate name",
        }

        has_first = any(n(field) in first_markers for field in fields)
        if has_first:
            return fields

        last_indices = [
            idx for idx, field in enumerate(fields)
            if n(field) in last_markers
        ]
        if not last_indices:
            return fields

        first_last_index = min(last_indices)
        candidates = [
            (idx, field)
            for idx, field in enumerate(fields[:first_last_index])
            if n(field) in generic_markers and field.kind in {
                "text", "email", "textarea"
            }
        ]
        if not candidates:
            return fields

        # Nearest generic Name before Last Name wins.
        _, field = candidates[-1]
        field.label = "First Name"
        field.fingerprint = stable_hash(
            field.fingerprint, "paired-first-name"
        )
        return fields

    @staticmethod
    def _repair_option_semantics(fields: list[DetectedField]) -> list[DetectedField]:
        """Use option content to correct obviously wrong wrapper-derived labels."""
        for field in fields:
            if field.kind not in {"select", "combobox"} or not field.options:
                continue
            label = normalize_text(field.label)
            if looks_like_country_option_list(field.options):
                # A dropdown whose options are Austria/Belgium/.../Turkey is a
                # Country control even if a nested wrapper made the extractor
                # inherit the preceding City/Region label.
                if label in {
                    "", "city", "town", "region", "state", "province",
                    "location", "address", "code",
                }:
                    field.label = "Country"
                    field.fingerprint = stable_hash(field.fingerprint, "option-country")
        return fields

    def _select_scope(self) -> Scope:
        """Choose the frame that most resembles an application form.

        Raw input-count alone is unreliable: cookie/login/analytics iframes can
        contain more controls than the real five-field application.  Weight
        required/contact/file semantics so the actual candidate form wins.
        """
        best: Scope = self.page
        best_score = -1
        scopes = [self.page, *[frame for frame in self.page.frames if frame is not self.page.main_frame]]
        for scope in scopes:
            try:
                score = int(
                    scope.evaluate(
                        """
                        () => {
                          const visible = el => {
                            const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                            return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0;
                          };
                          const controls=[...document.querySelectorAll(
                            'input:not([type=hidden]), textarea, select, [role=combobox]'
                          )].filter(visible);
                          let score=controls.length;
                          for (const el of controls) {
                            const t=(el.type||'').toLowerCase();
                            const hint=[el.name,el.id,el.getAttribute('autocomplete'),el.getAttribute('aria-label'),el.placeholder]
                              .filter(Boolean).join(' ').toLowerCase();
                            if (el.required || el.getAttribute('aria-required')==='true') score += 4;
                            if (t==='file') score += 10;
                            if (t==='email' || /email/.test(hint)) score += 7;
                            if (t==='tel' || /phone|telephone|mobile/.test(hint)) score += 5;
                            if (/first.?name|given.?name|last.?name|surname|family.?name/.test(hint)) score += 5;
                            if (/country|nationality|citizenship/.test(hint)) score += 4;
                          }
                          if ([...document.querySelectorAll('button,input[type=submit]')].filter(visible).length) score += 2;
                          return score;
                        }
                        """
                    )
                )
            except Exception:
                continue
            if scope is self.page:
                score += 1
            if score > best_score:
                best = scope
                best_score = score
        return best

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

    def _try_global_phone_country_selector(self) -> bool:
        """Handle split phone widgets whose dial control is not adjacent to a TEL input.

        Oracle HCM/Redwood is the main example: the visible left control says
        ``Country code`` and the subscriber-number input is a plain text input.
        Older logic started from ``input[type=tel]`` and therefore never even
        discovered the country-code trigger.
        """
        scopes = [self.page, *[
            frame for frame in self.page.frames
            if frame is not self.page.main_frame
        ]]
        for scope in scopes:
            self._check_cancelled()
            try:
                status = scope.evaluate(r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>1 && r.height>1 && st.display!=='none'
                          && st.visibility!=='hidden';
                      };
                      const turkeyRx=/(turkey|turkiye|turquia|türkiye)/i;
                      const dial90=/\+?\s*90\b/;
                      document.querySelectorAll('[data-eaa-global-phone-trigger]').forEach(
                        el=>el.removeAttribute('data-eaa-global-phone-trigger')
                      );

                      const ownHint=el=>norm([
                        el.getAttribute?.('aria-label'), el.getAttribute?.('placeholder'),
                        el.getAttribute?.('title'), el.name, el.id, el.innerText
                      ].filter(Boolean).join(' '));
                      const wrapperText=el=>{
                        let cur=el.parentElement;
                        for(let depth=0;cur&&depth<5;depth++,cur=cur.parentElement){
                          const t=norm(cur.innerText||cur.textContent||'');
                          if(/phone number|telephone|mobile/.test(t)) return t.slice(0,700);
                        }
                        return '';
                      };
                      const candidates=[...document.querySelectorAll(
                        'select,[role="combobox"],[aria-haspopup="listbox"],button,'
                        +'input[role="combobox"],input[aria-haspopup="listbox"],'
                        +'[class*="selected-flag" i],[class*="flag-container" i],'
                        +'[class*="selected-country" i],[class*="country-selector" i],'
                        +'[class*="dial-code" i],[data-country-code],[data-dial-code]'
                      )].filter(visible);
                      for(const el of candidates){
                        const own=ownHint(el), wrap=wrapperText(el);
                        const codeOwn=/country code|dial code|calling code|phone code/.test(own);
                        const codeWrap=/country code|dial code|calling code|phone code/.test(wrap);
                        const phoneWrap=/phone number|telephone|mobile/.test(wrap);
                        const structuralHint=norm([
                          el.className, el.getAttribute?.('data-country-code'),
                          el.getAttribute?.('data-dial-code')
                        ].filter(Boolean).join(' '));
                        const structuralDial=/selected flag|flag container|selected country|country selector|dial code|iti/.test(structuralHint);
                        const tag=String(el.tagName||'').toLowerCase();
                        const role=norm(el.getAttribute?.('role'));
                        const popup=norm(el.getAttribute?.('aria-haspopup'));
                        const subscriberOwn=/phone number|telephone|mobile|subscriber/.test(own) && !codeOwn;

                        // Subscriber inputs MUST NEVER become a country-code
                        // trigger merely because their wrapper also contains a
                        // dial-code control. The v66 global fallback focused the
                        // phone input then typed 90,+90,Turkey,Türkiye into it.
                        if(tag==='input' && subscriberOwn) continue;
                        if(tag==='input' && !codeOwn && role!=='combobox' && popup!=='listbox') continue;
                        if(!(
                          codeOwn
                          || ((tag!=='input' || role==='combobox' || popup==='listbox') && codeWrap && phoneWrap)
                          || (structuralDial && phoneWrap)
                        )) continue;

                        if(tag==='select'){
                          const opts=[...(el.options||[])];
                          const wanted=opts.find(o=>dial90.test(clean(o.text)) && turkeyRx.test(norm(o.text)))
                            || opts.find(o=>dial90.test(clean(o.text)));
                          if(wanted){
                            const cur=el.options?.[el.selectedIndex];
                            if(cur && dial90.test(clean(cur.text)) && turkeyRx.test(norm(cur.text))){
                              return {status:'ready'};
                            }
                            el.value=wanted.value; wanted.selected=true;
                            el.dispatchEvent(new Event('input',{bubbles:true}));
                            el.dispatchEvent(new Event('change',{bubbles:true}));
                            return {status:'changed'};
                          }
                        }

                        const current=clean([
                          el.innerText,el.textContent,el.value,
                          el.getAttribute?.('aria-valuetext'),el.getAttribute?.('data-value'),
                          el.getAttribute?.('title')
                        ].filter(Boolean).join(' '));
                        if(dial90.test(current) && (turkeyRx.test(norm(current)) || /\+?\s*90\b/.test(current))){
                          return {status:'ready'};
                        }
                        el.setAttribute('data-eaa-global-phone-trigger','1');
                        return {status:'trigger'};
                      }
                      return {status:'none'};
                    }
                """) or {}
            except Exception:
                continue

            state = str(status.get("status") or "")
            if state in {"ready", "changed"}:
                self.page.wait_for_timeout(80)
                if self._any_verified_turkey_phone_country():
                    self._phone_country_ready = True
                    return state == "changed"
            if state != "trigger":
                continue

            try:
                trigger = scope.locator('[data-eaa-global-phone-trigger="1"]').first
                if not trigger.count() or not trigger.is_visible(timeout=300):
                    continue
                trigger.click(force=True, timeout=1200)
                self.page.wait_for_timeout(120)
            except Exception:
                continue

            # Search/typeahead is deterministic and bounded. Oracle JET, MUI,
            # React-Select and many custom listboxes all respond to one of these.
            for term in ("Turkey", "Türkiye", "+90", "90"):
                self._check_cancelled()
                try:
                    searches = scope.locator(
                        'input[role="searchbox"]:not([type="tel"]),'
                        'input[placeholder*="search" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i]),'
                        'input[aria-label*="search" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i]),'
                        'input[placeholder*="country" i]:not([type="tel"]):not([name*="phone" i]):not([id*="phone" i])'
                    )
                    typed = False
                    for i in range(min(searches.count(), 6)):
                        box = searches.nth(i)
                        if box.is_visible(timeout=120):
                            box.fill(term, timeout=500)
                            typed = True
                            self.page.wait_for_timeout(70)
                            break
                    # Fail closed when the widget exposes no dedicated
                    # search/typeahead input. Global keyboard typing can land in
                    # the subscriber phone box and corrupt it. We can still click
                    # an already-rendered option below without typing anything.
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_try_global_phone_country_selector")

                try:
                    clicked = bool(scope.evaluate(r"""
                        () => {
                          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                          const norm=v=>clean(v).normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                          const visible=el=>{
                            const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                            return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';
                          };
                          const nodes=[...document.querySelectorAll(
                            '[role="option"],[role="menuitem"],li,oj-option,oj-list-item-layout,'
                            +'[class*="option" i],[class*="result" i],[data-value]'
                          )].filter(visible);
                          const score=el=>{
                            const raw=clean((el.innerText||el.textContent||'')+' '+(el.getAttribute?.('aria-label')||''));
                            const t=norm(raw);
                            if(/turkey|turkiye|turquia/.test(t) && /\+?\s*90\b/.test(raw)) return 4;
                            if(/^\+?\s*90\b/.test(raw) || /\(\+?\s*90\)/.test(raw)) return 3;
                            if(/turkey|turkiye|turquia/.test(t)) return 2;
                            return 0;
                          };
                          const best=nodes.map(el=>({el,s:score(el)})).filter(x=>x.s>0).sort((a,b)=>b.s-a.s)[0];
                          if(!best) return false;
                          best.el.click();
                          return true;
                        }
                    """))
                except Exception:
                    clicked = False
                if clicked:
                    self.page.wait_for_timeout(120)
                    if self._any_verified_turkey_phone_country():
                        self._phone_country_ready = True
                        return True

                try:
                    self.page.keyboard.press("Escape")
                    trigger.click(force=True, timeout=600)
                    self.page.wait_for_timeout(60)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_try_global_phone_country_selector")

            try:
                self.page.keyboard.press("Escape")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_try_global_phone_country_selector")
        return False

    def _ensure_phone_country_selector(self) -> bool:
        """Set a split phone-country widget to Türkiye/+90 without list crawling.

        Fast path:
        1. native select -> one browser-side option scan/change;
        2. custom dropdown -> open once, use its country-search input when
           available, then click Turkey/Türkiye/+90 in one DOM pass;
        3. bounded 4-pass virtual-list fallback.

        The successful country state is cached for the whole application session,
        so the same 200+ country widget is never scanned again.
        """
        if self._phone_country_ready:
            if self._any_verified_turkey_phone_country():
                return False
            self._phone_country_ready = False

        self._check_cancelled()
        scopes = [self.page, *[
            frame for frame in self.page.frames
            if frame is not self.page.main_frame
        ]]

        # Native and custom phone widgets are identified only around tel-like
        # inputs, so the applicant's separate Country field is never touched.
        for scope in scopes:
            self._check_cancelled()
            try:
                result = scope.evaluate(
                    r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>0 && r.height>0
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const turkeyRx=/(turkey|turkiye|turquia|türkiye)/i;
                      const dialRx=/\+\s*90\b/;

                      const tels=[...document.querySelectorAll(
                        'input[type="tel"], input[autocomplete="tel"], '
                        + 'input[autocomplete="tel-national"], '
                        + 'input[name*="phone" i], input[id*="phone" i], '
                        + 'input[name*="mobile" i], input[id*="mobile" i]'
                      )].filter(visible);

                      for(const tel of tels.slice(0,8)){
                        const wrapper=tel.parentElement.closest(
                          '[class*="phone" i], [class*="tel" i], '
                          + '[class*="mobile" i], .form-group, .field, '
                          + '[class*="input-container" i], section, fieldset'
                        ) || tel.parentElement;

                        // Hidden styled native SELECTs are common.  Visibility is
                        // intentionally NOT required here.
                        for(const sel of [...wrapper.querySelectorAll('select')].slice(0,10)){
                          const opts=[...(sel.options||[])];
                          const dialCount=opts.filter(o=>/\+\s*\d{1,4}\b/.test(clean(o.text))).length;
                          const own=norm((sel.name||'')+' '+(sel.getAttribute('aria-label')||''));
                          const namedPhoneCountry=/phone.*country|country.*phone|calling.*code|dial.*code/.test(own);
                          if(dialCount < 8 && !namedPhoneCountry) continue;
                          const wanted=opts.find(o=>
                            dialRx.test(clean(o.text))
                            && turkeyRx.test(norm(o.text))
                          ) || opts.find(o=>dialRx.test(clean(o.text)))
                            || (namedPhoneCountry && opts.find(o=>turkeyRx.test(norm(o.text))));
                          if(!wanted) continue;
                          const current=sel.options?.[sel.selectedIndex];
                          const already=current
                            && current.value === wanted.value;
                          if(!already){
                            sel.value=wanted.value;
                            wanted.selected=true;
                            sel.dispatchEvent(new Event('input',{bubbles:true}));
                            sel.dispatchEvent(new Event('change',{bubbles:true}));
                          }
                          return {status: already ? 'ready' : 'changed'};
                        }

                        // Detect an already selected custom +90 button.
                        const nodes=[...wrapper.querySelectorAll(
                          'button,[role="button"],[role="combobox"],'
                          + '[aria-haspopup="listbox"],[class*="country" i],'
                          + '[class*="dial" i],[class*="flag" i]'
                        )].filter(visible);
                        for(const node of nodes){
                          const txt=clean(
                            (node.innerText||'')+' '
                            +(node.getAttribute('aria-label')||'')+' '
                            +(node.getAttribute('title')||'')
                          );
                          if(dialRx.test(txt) && turkeyRx.test(norm(txt))){
                            return {status:'ready'};
                          }
                        }

                        // Return one likely trigger for Python to click.
                        for(const node of nodes){
                          const txt=clean(
                            (node.innerText||'')+' '
                            +(node.getAttribute('aria-label')||'')+' '
                            +(node.getAttribute('title')||'')
                          );
                          if(
                            /\+\s*\d{1,4}\b/.test(txt)
                            || /country|dial|calling|flag|phone/i.test(txt)
                            || node.getAttribute('role')==='combobox'
                            || node.getAttribute('aria-haspopup')==='listbox'
                          ){
                            if(!node.dataset.eaaPhoneTrigger){
                              node.dataset.eaaPhoneTrigger='1';
                            }
                            return {status:'trigger'};
                          }
                        }
                      }
                      return {status:'none'};
                    }
                    """
                ) or {}
            except Exception:
                continue

            status = str(result.get("status") or "")
            if status in {"ready", "changed"}:
                self.page.wait_for_timeout(55)
                self.page.evaluate("() => new Promise(requestAnimationFrame)")
                if self._any_verified_turkey_phone_country():
                    self._phone_country_ready = True
                    return status == "changed"
                # A framework may ignore raw select.value/change on a styled
                # widget. Never cache an attempted mutation as accepted state.
                self._phone_country_ready = False
            if status != "trigger":
                continue

            # Open the custom country dropdown once.
            try:
                trigger = scope.locator('[data-eaa-phone-trigger="1"]').first
                if not trigger.count():
                    continue
                trigger.click(force=True, timeout=1200)
                self.page.wait_for_timeout(80)
            except Exception:
                continue

            # Prefer the widget's search box. Between-style forms expose exactly
            # this ("Search by country..."), which turns a 200-option crawl into
            # two tiny DOM operations.
            try:
                search = scope.locator(
                    'input[placeholder*="country" i], '
                    'input[aria-label*="country" i], '
                    'input[placeholder*="search" i][role!="combobox"]'
                )
                for i in range(min(search.count(), 8)):
                    box = search.nth(i)
                    try:
                        if not box.is_visible():
                            continue
                        box.fill("Turkey")
                        self.page.wait_for_timeout(70)
                        break
                    except Exception:
                        continue
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_ensure_phone_country_selector")

            # One-pass option click, with a tiny virtual-list fallback.
            for _ in range(4):
                self._check_cancelled()
                try:
                    clicked = bool(scope.evaluate(
                        r"""
                        () => {
                          const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                          const norm=v=>clean(v).normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                          const visible=el=>{
                            if(!el) return false;
                            const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                            return r.width>0 && r.height>0
                              && st.display!=='none' && st.visibility!=='hidden';
                          };
                          const candidates=[...document.querySelectorAll(
                            '[role="option"],[role="listbox"] li,[role="menuitem"],'
                            +'[class*="option" i],[class*="country" i] li'
                          )].filter(visible);
                          const score=el=>{
                            const t=norm(el.innerText||el.textContent||'');
                            if(/turkey|turkiye|turquia/.test(t) && /\+\s*90\b/.test(t)) return 3;
                            if(/\+\s*90\b/.test(t)) return 2;
                            if(/turkey|turkiye|turquia/.test(t)) return 1;
                            return 0;
                          };
                          const best=candidates
                            .map(el=>({el,s:score(el)}))
                            .filter(x=>x.s>0)
                            .sort((a,b)=>b.s-a.s)[0];
                          if(best){
                            best.el.click();
                            return true;
                          }

                          // Scroll only the open listbox, never the page.
                          const boxes=[...document.querySelectorAll(
                            '[role="listbox"],[class*="menu" i],[class*="dropdown" i]'
                          )].filter(visible);
                          const box=boxes.find(el=>el.scrollHeight>el.clientHeight+20);
                          if(box){
                            box.scrollTop=Math.min(
                              box.scrollHeight,
                              box.scrollTop+Math.max(240,box.clientHeight*.9)
                            );
                          }
                          return false;
                        }
                        """
                    ))
                except Exception:
                    clicked = False
                if clicked:
                    self.page.wait_for_timeout(90)
                    if self._any_verified_turkey_phone_country():
                        self._phone_country_ready = True
                        return True
                    # Click happened, but the widget did not actually select
                    # Türkiye/+90. Continue with the next deterministic route.
                    self._phone_country_ready = False
                self.page.wait_for_timeout(60)

            try:
                self.page.keyboard.press("Escape")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_ensure_phone_country_selector")

        # Oracle/Redwood fallback: discover a visible Country-code control even
        # when the subscriber number is a plain text input rather than TEL.
        try:
            if self._try_global_phone_country_selector():
                return True
        except Exception as exc:
            print(f"      ! global phone-country fallback skipped: {type(exc).__name__}: {exc}")
        return False

    #: WHAT A CONSENT LOOKS LIKE ONCE IT HAS BEEN GIVEN.
    #:
    #: SuccessFactors answers an accepted data-privacy statement by writing
    #: "Data privacy statement has been accepted." beside the link that opened
    #: it. Nothing else changes -- the hidden `fbclc_dpcsId` holds the
    #: statement's id (241) before AND after, so it is not a receipt.
    #:
    #: These are COMPLETED statements, never invitations: the opener itself
    #: reads "Click to read and accept the data privacy statement", so a bare
    #: /accept/ would read the invitation as proof it had been done.
    _CONSENT_RECEIPT_JS = r"""
      /(has been accepted|have been accepted|was accepted|you have accepted
        |already accepted|accepted on|acceptance recorded
        |wurde akzeptiert|akzeptiert am|wurde angenommen
        |a ete accepte|a été accepté|accepte le|accepté le
        |ha sido aceptado|aceptado el|fue aceptado
        |e stato accettato|è stato accettato|accettato il
        |is geaccepteerd|geaccepteerd op
        |kabul edildi|kabul edilmistir|kabul edilmiştir|onaylandi|onaylandı)/i
    """

    def accept_privacy_dialog(self) -> int:
        """Open a privacy statement, press its Accept, and prove it took.

        Three things this has to get right, all measured on a live TELUS
        SuccessFactors account page:

        * **The page's own wrapper is `class="modal"`.** The whole Create
          Account form sits in one, and its text mentions privacy because the
          consent LINK is inside it. The old test -- "is there a visible
          modal-ish container whose text is legal?" -- was therefore satisfied
          by the form itself, so the opener was never clicked, no Accept button
          was ever found inside it, and the function returned 0 on every round
          for as long as the run lasted. A container is only a dialog here if
          it carries an ACCEPT ACTION of its own.
        * **The dialog does not arrive in 80ms.** It is fetched. The wait polls
          to 2.5s instead of sleeping once and giving up.
        * **An accepted consent has to be legible afterwards, or it is done
          again.** The receipt is a sentence next to the opener, so it is read
          BEFORE anything is clicked -- an already-accepted statement is left
          alone -- and again after, as proof.

        Marketing is never accepted here, and Decline/Print/Close are never
        pressed.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)
        accepted = 0
        for scope in scopes:
            try:
                result = scope.evaluate(
                    r"""
                    async (receiptSource) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                        return r.width>0&&r.height>0&&s.display!=='none'
                          &&s.visibility!=='hidden'&&Number(s.opacity||1)>0;
                      };
                      const RECEIPT=new RegExp(
                        receiptSource.replace(/^\s*\/|\/i\s*$/g,'')
                          .replace(/\s*\n\s*/g,''), 'i');
                      const legal=/(privacy|data processing|personal data|data protection|consent statement|privacy notice|datenschutz|personendaten|persoonsgegevens|privacidad|protection des donnees)/i;
                      const marketing=/(newsletter|marketing|promotional|advertis|job alert|product update|commercial communication)/i;
                      const accept=/^(accept|accept all|accept and continue|agree|i agree|acknowledge|consent|continue|accepteren|akkoord|accepter|aceptar|accetta|zustimmen|akzeptieren|kabul et|kabul ediyorum)(?:\s*(?:&|and)\s*continue)?$/i;
                      const reject=/^(decline|reject|disagree|print|cancel|close|back|weigern|ablehnen|reddet)$/i;
                      const openerRx=/(read and accept|accept|acknowledge).{0,40}(privacy|data)|data privacy statement/i;

                      const actionsIn=root=>[...root.querySelectorAll(
                        'button,[role="button"],input[type="button"],input[type="submit"]'
                      )].filter(visible);
                      // WHAT THE CONSENT IS, NOT EVERY WORD IT CONTAINS.
                      //
                      // TELUS's privacy commitment runs to 14,918 characters
                      // and says, twice, that it may "send you custom job
                      // alerts if you have configured them" -- a disclosure of
                      // what it does with the applicant's data. Testing the
                      // whole body for marketing wording vetoed the entire
                      // legal dialog on that sentence, so the Accept button
                      // three inches below it was never pressed and a required
                      // consent could not be given at all.
                      //
                      // A dialog's PURPOSE is its title, not its small print.
                      // TELUS's dialog has NO heading element -- its title is
                      // simply the first line of the text, "TELUS | Our
                      // Privacy Commitment to Job Applicants". So the title is
                      // the heading when there is one and the opening words
                      // when there is not.
                      const purposeOf=root=>{
                        const head=root.querySelector('h1,h2,h3,h4,h5,legend,[class*="title" i],[class*="header" i]');
                        const headText=head?clean(head.innerText||head.textContent||''):'';
                        if(headText) return headText.slice(0,160);
                        return clean(root.innerText||root.textContent||'').slice(0,120);
                      };

                      const acceptIn=root=>actionsIn(root).find(el=>{
                        const label=clean(el.innerText||el.value||el.getAttribute('aria-label')||'');
                        return accept.test(label)&&!reject.test(label);
                      });

                      // A DIALOG IS A CONTAINER THAT OFFERS TO ACCEPT SOMETHING.
                      // Without this the page's own class="modal" form qualifies.
                      const legalDialogs=()=>[...document.querySelectorAll(
                        '[role="dialog"],[aria-modal="true"],dialog,[class*="modal" i],[class*="dialog" i]'
                      )].filter(el=>{
                        if(!visible(el)) return false;
                        const text=clean(el.innerText||el.textContent||'');
                        if(!legal.test(text)) return false;
                        // A privacy notice that DISCLOSES marketing is still a
                        // privacy notice; a newsletter box announces itself as
                        // one in its title. So marketing only vetoes when the
                        // title is not also legal.
                        const purpose=purposeOf(el);
                        if(marketing.test(purpose)&&!legal.test(purpose)) return false;
                        return !!acceptIn(el);
                      });

                      const findOpener=()=>[...document.querySelectorAll(
                        'button,[role="button"],a'
                      )].filter(visible).find(el=>{
                        const label=clean(el.innerText||el.textContent||el.getAttribute('aria-label')||'');
                        if(!openerRx.test(label)) return false;
                        const href=clean(el.getAttribute?.('href')||'');
                        return !el.matches('a[href]')||!href||href.startsWith('#')
                          ||/^javascript:/i.test(href);
                      });

                      // The words that appear BESIDE the opener once it is done.
                      const receiptNear=opener=>{
                        if(!opener) return '';
                        const own=clean(opener.innerText||opener.textContent||'');
                        let node=opener;
                        for(let i=0;i<4&&node;i++,node=node.parentElement){
                          let text=clean(node.innerText||node.textContent||'');
                          if(!text) continue;
                          if(own) text=clean(text.split(own).join(' '));
                          if(RECEIPT.test(text)) return text.slice(0,120);
                          if(text.length>400) break;
                        }
                        return '';
                      };

                      const opener=findOpener();
                      const already=receiptNear(opener);
                      if(already) return {status:'already', receipt:already};

                      let dialogs=legalDialogs();
                      if(!dialogs.length&&opener){
                        opener.click();
                        // FETCHED, NOT INSTANT. 80ms found nothing here.
                        for(let waited=0;waited<2500&&!dialogs.length;waited+=150){
                          await new Promise(r=>setTimeout(r,150));
                          dialogs=legalDialogs();
                        }
                      }
                      if(!dialogs.length){
                        // A CONSENT THAT WILL NOT OPEN MAY BE WAITING FOR THE
                        // FORM. SuccessFactors says so in its own source:
                        //   function validateAndOpenDpcsDialog(dpcs2Enabled) {
                        //     // Check if country is selected before opening
                        //     if(!validateCountry()) { checkforMandatory(...) }
                        // Clicking the link on an incomplete form opens
                        // nothing -- it reveals "TELUS Data Privacy Statement
                        // is required" and focuses the country box. That is
                        // not a broken opener and not a missing dialog; it is
                        // "fill the form first", and the caller has to tell
                        // the difference or it repeats the click for the life
                        // of the run.
                        const blockers=[...document.querySelectorAll(
                          '[class*="alidation" i],[class*="error" i],[role="alert"]'
                        )].filter(visible)
                          .map(el=>clean(el.innerText||el.textContent||''))
                          .filter(Boolean);
                        if(blockers.length){
                          return {status:'blocked_by_form', opener:!!opener,
                                  blockers:blockers.slice(0,4)};
                        }
                        return {status:'no_dialog', opener:!!opener};
                      }

                      for(const dialog of dialogs){
                        const target=acceptIn(dialog);
                        if(!target) continue;
                        const label=clean(target.innerText||target.value||'');
                        target.click();
                        await new Promise(r=>setTimeout(r,150));
                        await new Promise(requestAnimationFrame);
                        const gone=!dialog.isConnected||!visible(dialog);
                        const receipt=receiptNear(opener||findOpener());
                        if(gone||receipt){
                          return {status:'accepted', button:label,
                                  receipt:receipt, dialogGone:gone};
                        }
                        return {status:'unverified', button:label};
                      }
                      return {status:'no_accept_action'};
                    }
                    """,
                    self._CONSENT_RECEIPT_JS,
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "accept_privacy_dialog")
                continue

            outcome = str((result or {}).get("status") or "")
            if outcome == "accepted":
                accepted += 1
                print(
                    "      ✓ gizlilik beyanı kabul edildi"
                    + (f" ({str((result or {}).get('receipt') or '')[:60]})"
                       if (result or {}).get("receipt") else "")
                )
                obs.event(
                    "consent.dialog_accepted",
                    button=str((result or {}).get("button") or "")[:40],
                    receipt=str((result or {}).get("receipt") or "")[:120],
                    dialog_gone=bool((result or {}).get("dialogGone")),
                )
            elif outcome == "already":
                # NOT a failure and NOT work to redo. Saying so is the whole
                # point: without it the next round opens the dialog again.
                obs.event(
                    "consent.dialog_already_accepted",
                    receipt=str((result or {}).get("receipt") or "")[:120],
                )
            elif outcome == "unverified":
                obs.event(
                    "consent.dialog_unverified", level="WARNING",
                    button=str((result or {}).get("button") or "")[:40],
                )
            elif outcome == "blocked_by_form":
                # Expected while the form is still being filled, so INFO, not
                # WARNING: the pre-submit sweep asks again once every field is
                # answered, which is when the site will actually open it.
                blockers = [str(x)[:80] for x in ((result or {}).get("blockers") or [])]
                print(
                    "      ~ gizlilik beyanı henüz açılmıyor; form eksik: "
                    + "; ".join(blockers)[:110]
                )
                obs.event(
                    "consent.dialog_blocked_by_form",
                    blockers="; ".join(blockers)[:200],
                )
            elif outcome == "no_accept_action":
                obs.event("consent.dialog_without_accept", level="WARNING")
        return accepted

    def accept_required_consents(self) -> int:
        """Accept mandatory legal/privacy/data-processing consent controls.

        Handles both native checkboxes and modern custom controls implemented as
        hidden inputs + label/span/button/div widgets.  The matcher is deliberately
        narrow: required/legal consent is accepted, marketing/newsletter/SMS stays
        off, while talent-pool/future-role retention remains owned by the separate
        future-opportunity policy.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)

        total = 0
        for scope in scopes:
            self._check_cancelled()
            try:
                clicked = int(scope.evaluate(
                    r"""
                    async () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>0 && r.height>0;
                      };

                      const legalRx=/(consent|agree|accept|terms|privacy|privacy policy|data processing|personal data|processing your data|processing of.*data|candidate privacy|recruitment privacy|datenschutz|einwillig|zustimm|bedingungen|acepto|aceptar|consentimiento|privacidad|j'accepte|accepte|consenso|politica de privacidad|política de privacidad|informativa privacy|tratamiento de datos|proteccion de datos|protección de datos|akkoord|privacy\s*beleid|voorwaarden|toestemming|persoonsgegevens|gegevensverwerking)/i;
                      const strongLegalRx=/(i\s+(?:have\s+)?(?:read|understand|agree|accept|consent)|i\s+confirm|i\s+acknowledge|i\s+hereby\s+consent|agree\s+to\s+(?:the\s+)?(?:privacy|terms)|accept\s+(?:the\s+)?(?:privacy|terms)|consent\s+to\s+(?:the\s+)?processing|process(?:ing)?\s+of\s+my\s+personal\s+data|ik\s+ga\s+akkoord|ik\s+heb.*(?:gelezen|begrepen)|akkoord\s+met.*privacy|toestemming.*persoonsgegevens|verwerking.*persoonsgegevens)/i;
                      const requiredRx=/(must be accepted|must accept|please accept|required field|required|is required|please agree|accept.*required|consent.*required|mandatory|muss akzeptiert|erforderlich|pflichtfeld|obligatoire|requerido|debe aceptar|debe ser aceptado|obbligatorio|verplicht|vereist|moet.*akkoord|akkoord.*verplicht)/i;
                      const marketingRx=/(newsletter|marketing|promotional|advertis|offers|job alerts|job notifications|email updates|receive emails|send me emails|email me|email communications|sms updates|text messages|commercial communications|product updates)/i;
                      const futureRx=/(talent pool|talent community|future positions|future job opportunities|other suitable positions|retain my cv|retain my resume|keep my cv|keep my resume|future roles|12 months|24 months)/i;

                      const stateOf=el=>{
                        if(!el) return false;
                        if(el.matches?.('input[type="checkbox"]')) return !!el.checked;
                        if(el.getAttribute?.('aria-checked')==='true') return true;
                        const state=norm(el.getAttribute?.('data-state')||'');
                        if(['checked','on','true','selected'].includes(state)) return true;
                        const pressed=el.getAttribute?.('aria-pressed');
                        if(pressed==='true') return true;
                        const cls=norm(el.className||'');
                        return /(^|\s)(checked|is-checked|selected)(\s|$)/.test(cls);
                      };

                      const errorTextFor=wrapper=>{
                        if(!wrapper) return '';
                        const nodes=[...wrapper.querySelectorAll?.(
                          '[role="alert"],[aria-live],[class*="error" i],'
                          +'[class*="invalid" i],[class*="feedback" i]'
                        )||[]];
                        return clean(nodes.filter(visible).map(n=>n.innerText||n.textContent||'').join(' '));
                      };

                      const wrapperFor=el=>el?.closest?.(
                        'label,fieldset,[role="group"],[class*="field" i],'
                        +'[class*="consent" i],[class*="privacy" i],'
                        +'[class*="checkbox" i],[class*="check" i],div,li'
                      ) || el?.parentElement;

                      const textFor=(el,wrapper)=>{
                        const id=el?.id||'';
                        const explicit=id
                          ? document.querySelector(`label[for="${CSS.escape(id)}"]`)
                          : null;
                        // Prefer the control's OWN label. Broad wrapper text may
                        // contain two neighbouring checkboxes (legal + future
                        // roles) and would contaminate policy classification.
                        const local=clean([
                          explicit?.innerText,
                          el?.closest?.('label')?.innerText,
                          el?.getAttribute?.('aria-label'),
                          el?.getAttribute?.('title')
                        ].filter(Boolean).join(' '));
                        if(local) return local.slice(0,1800);
                        const nearest=wrapper?.querySelector?.(
                          'label,[class*="label" i],[class*="text" i],p,span'
                        );
                        const contextual=clean(
                          nearest?.innerText || nearest?.textContent
                          || wrapper?.innerText || wrapper?.textContent || ''
                        );
                        return contextual.slice(0,2600);
                      };

                      const isRequired=(el,wrapper,text)=>{
                        const err=errorTextFor(wrapper);
                        const explicitRequired=!!el?.required
                          || el?.getAttribute?.('aria-required')==='true'
                          || wrapper?.getAttribute?.('aria-required')==='true'
                          || /(^|\s)\*(\s|$)/.test(text)
                          || requiredRx.test(err)
                          || requiredRx.test(text);
                        if(explicitRequired) return true;

                        // Many ATS legal acknowledgements omit native `required`
                        // until submit.  A strong privacy/terms acknowledgement
                        // is functionally mandatory unless it is clearly an
                        // optional communication/future-role opt-in.
                        return strongLegalRx.test(text)
                          && !marketingRx.test(text)
                          && !futureRx.test(text);
                      };

                      const clickAndVerify=async(target,stateNode,wrapper)=>{
                        const node=stateNode||target;
                        const native=(node?.matches?.('input[type="checkbox"]') ? node : null)
                          || wrapper?.querySelector?.('input[type="checkbox"]');
                        const stateful=!!native
                          || node?.getAttribute?.('role')==='checkbox'
                          || node?.hasAttribute?.('aria-checked')
                          || node?.hasAttribute?.('aria-pressed')
                          || node?.hasAttribute?.('data-state')
                          || wrapper?.querySelector?.('[role="checkbox"],[aria-checked],[aria-pressed],[data-state]');
                        // V68: a Privacy Policy / Terms hyperlink is INFORMATION,
                        // never a consent control. Refuse any click whose state
                        // cannot be verified as checkbox/toggle state.
                        if(!stateful) return false;
                        if(target?.matches?.('a[href],[role="link"]')) return false;
                        if(stateOf(node) || stateOf(wrapper)) return false;
                        try{ target.click(); }
                        catch(_){
                          try{ target.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true})); }
                          catch(__){ return false; }
                        }
                        await new Promise(resolve=>setTimeout(resolve,35));
                        if(stateOf(node) || stateOf(wrapper)) return true;

                        // Framework-neutral fallback for a real native checkbox.
                        // This is legal-consent-only and still verifies state.
                        if(native && !native.checked){
                          try{
                            const setter=Object.getOwnPropertyDescriptor(
                              HTMLInputElement.prototype,'checked'
                            )?.set;
                            setter?.call(native,true);
                            native.dispatchEvent(new Event('input',{bubbles:true}));
                            native.dispatchEvent(new Event('change',{bubbles:true}));
                          }catch(_){}
                          await new Promise(resolve=>setTimeout(resolve,25));
                        }
                        return stateOf(native||node) || stateOf(wrapper);
                      };

                      let count=0;
                      const handled=new Set();

                      // PASS 1 — native/ARIA/stateful checkbox controls.
                      const controls=[...document.querySelectorAll(
                        'input[type="checkbox"],[role="checkbox"],'
                        +'button[aria-pressed],[data-state],'
                        +'[class*="checkbox" i],[class*="check-box" i]'
                      )];
                      for(const el of controls){
                        if(handled.has(el)) continue;
                        const wrapper=wrapperFor(el);
                        const clickable=(
                          el.closest?.('label')
                          || wrapper?.querySelector?.('label')
                          || (visible(el) ? el : null)
                          || wrapper
                        );
                        if(!clickable || !visible(clickable)) continue;
                        const text=textFor(el,wrapper);
                        if(!legalRx.test(text)) continue;
                        if(marketingRx.test(text)) continue;
                        if(futureRx.test(text)) continue; // separate policy
                        if(stateOf(el)) continue;
                        if(!isRequired(el,wrapper,text)) continue;

                        if(await clickAndVerify(clickable,el,wrapper)){
                          count++;
                          handled.add(el);
                        }
                      }

                      // PASS 2 — label/text driven custom widgets.  Covers ATS
                      // components where the visible square is only a span/div
                      // and the real input is hidden or absent.
                      const textNodes=[...document.querySelectorAll(
                        'label,p,span,div,li'
                      )].filter(visible);
                      for(const textNode of textNodes){
                        const raw=clean(textNode.innerText||textNode.textContent||'');
                        if(raw.length<12 || raw.length>1800) continue;
                        if(!legalRx.test(raw)) continue;
                        if(marketingRx.test(raw) || futureRx.test(raw)) continue;

                        const wrapper=textNode.closest(
                          'label,[class*="field" i],[class*="consent" i],'
                          +'[class*="privacy" i],[class*="checkbox" i],'
                          +'[class*="check" i],div,li'
                        ) || textNode.parentElement;
                        if(!wrapper || !visible(wrapper)) continue;

                        const native=wrapper.querySelector?.(
                          'input[type="checkbox"],[role="checkbox"]'
                        );
                        if(native && stateOf(native)) continue;
                        if(!isRequired(native,wrapper,raw)) continue;

                        const candidate=(
                          wrapper.querySelector?.(
                            'input[type="checkbox"],[role="checkbox"],'
                            +'[aria-checked],[aria-pressed],[data-state],'
                            +'label[for] [class*="checkbox" i],label[for] [class*="checkmark" i],'
                            +'[class*="checkbox" i],[class*="checkmark" i],[class*="check-box" i]'
                          )
                          || (native ? textNode.closest?.('label') : null)
                        );
                        // Never fall back to arbitrary legal text. In particular
                        // a bare <a href="...privacy-policy">Privacy Policy</a>
                        // must not become a clickable consent candidate.
                        if(!candidate || !visible(candidate)) continue;
                        if(candidate.matches?.('a[href],[role="link"]')) continue;

                        const stateNode=native || candidate;
                        if(stateOf(stateNode)) continue;
                        if(await clickAndVerify(candidate,stateNode,wrapper)) count++;
                      }

                      return count;
                    }
                    """
                ) or 0)
                total += clicked
            except Exception:
                continue

        if total:
            self.page.wait_for_timeout(90)
        return total

    def _expand_collapsed_sections(self) -> dict[str, Any]:
        """Open collapsed accordion panels so their fields can be filled.

        ``_progressive_reveal_more_fields`` only scrolls, which reveals nothing
        on a form whose remaining fields live inside collapsed panels. A
        SuccessFactors application does exactly that: "My Documents" is open
        while "Profile Information" and "Job-Specific Information" are shut, so
        the engine saw a three-control form and considered it finished.

        Two strategies, cheapest first:

        1. An explicit "Expand all sections" control, which that page offers and
           which opens everything in one click.
        2. Otherwise individual headers carrying ``aria-expanded="false"``.

        Both are restricted to controls that are plausibly section headers, and
        anything whose text looks like submit / apply / save / delete / sign-out
        is refused outright -- a wrong click here submits a half-filled
        application, so the pass declines rather than guesses.
        """
        self._scope = self._select_scope()
        try:
            result = self._scope.evaluate(
                r"""
                () => {
                  const NEVER = /(submit|apply|save|send|delete|remove|sign\s*out|log\s*out|cancel|withdraw|collapse|back|previous|gonder|kaydet|sil|iptal|geri)/i;
                  const EXPAND_ALL = /^\s*[+\-]?\s*(expand all( sections)?|alle (bereiche )?(ein|auf)klappen|tout d(e|é)velopper|expandir todo|espandi tutto|tumunu genislet|tümünü genişlet)\s*$/i;
                  const vis = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                    return r.width > 8 && r.height > 8 && s.display !== 'none' &&
                           s.visibility !== 'hidden' && s.pointerEvents !== 'none';
                  };
                  const label = el => (el.innerText || el.textContent ||
                                       el.getAttribute('aria-label') || '').trim();

                  // A FORM SECTION IS NEVER IN THE SITE'S CHROME.
                  //
                  // This pass opens collapsed sections to reveal the fields
                  // inside them. On Lenovo's application-method page it found
                  // the navigation and the locale menu instead -- both carry
                  // aria-expanded="false" -- and clicked them on every round:
                  // `[SECTION-EXPAND] headers clicked=2 大學 | 中文 - 繁體`,
                  // over and over, translating the page English -> Français ->
                  // 中文 while the three routes it needed sat untouched. The
                  // run spent 25 steps there and ended having applied to
                  // nothing.
                  //
                  // Nothing is lost by refusing the chrome: a collapsible
                  // fieldset does not live in a header, a nav or a footer.
                  const CHROME = 'header,nav,footer,[role="banner"],'
                    + '[role="navigation"],[role="contentinfo"],'
                    + '[class*="header" i],[class*="navbar" i],[class*="footer" i]';
                  const inChrome = el => {
                    try { return !!el.closest(CHROME); } catch (_) { return false; }
                  };
                  const clickable = [...document.querySelectorAll(
                    'button,a[href],[role="button"],summary,[aria-expanded]')]
                    .filter(el => vis(el) && !inChrome(el));

                  // 1. an explicit expand-all control
                  for (const el of clickable) {
                    const t = label(el).replace(/\s+/g, ' ');
                    if (t.length <= 40 && EXPAND_ALL.test(t) && !NEVER.test(t)) {
                      el.click();
                      return {clicked: 1, strategy: 'expand_all', text: t.slice(0, 60)};
                    }
                  }

                  // 2. individual collapsed headers
                  let clicked = 0; const texts = [];
                  for (const el of clickable) {
                    if (clicked >= 6) break;
                    if ((el.getAttribute('aria-expanded') || '') !== 'false') continue;
                    const t = label(el).replace(/\s+/g, ' ');
                    if (!t || t.length > 80 || NEVER.test(t)) continue;
                    // A header opens a panel; it does not itself hold inputs.
                    if (el.querySelector('input,textarea,select')) continue;
                    // A combobox/listbox toggle also uses aria-expanded and must
                    // not be opened here -- the field pipeline owns those.
                    const role = (el.getAttribute('role') || '').toLowerCase();
                    if (role === 'combobox' || role === 'listbox' || role === 'option') continue;
                    if (el.closest('[role="combobox"],[role="listbox"]')) continue;
                    el.click(); clicked++; texts.push(t.slice(0, 40));
                  }
                  return {clicked, strategy: 'headers', text: texts.join(' | ')};
                }
                """
            ) or {}
            result = dict(result)
            if int(result.get("clicked") or 0):
                obs.event(
                    "form.sections_expanded",
                    strategy=str(result.get("strategy") or ""),
                    clicked=int(result.get("clicked") or 0),
                    sections=str(result.get("text") or "")[:200],
                )
                print(
                    f"      [SECTION-EXPAND] {result.get('strategy')} "
                    f"clicked={result.get('clicked')} {str(result.get('text') or '')[:70]}"
                )
            return result
        except Exception as _obs_exc:  # noqa: BLE001 - reveal must never break the loop
            obs.swallowed(_obs_exc, "_expand_collapsed_sections")
            return {"clicked": 0}

    def _progressive_reveal_more_fields(self) -> dict[str, Any]:
        """Scroll one bounded viewport to trigger lazy same-page form controls.

        The strict field cursor calls this only when all currently-mounted
        controls are resolved, so it cannot jump over an unanswered field.
        Prefer a scrollable form/container; fall back to the document scroller.
        """
        self._scope = self._select_scope()
        try:
            result = self._scope.evaluate(
                r"""
                () => {
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>40&&r.height>40&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const controls=el=>el.querySelectorAll?.('input,textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]').length||0;
                  const candidates=[...document.querySelectorAll('form,main,[role="main"],section,div')]
                    .filter(el=>visible(el)&&el.scrollHeight>el.clientHeight+120&&controls(el)>=2)
                    .map(el=>({el,room:el.scrollHeight-el.clientHeight,controls:controls(el)}))
                    .filter(x=>x.el.scrollTop < x.room-8)
                    .sort((a,b)=>(b.controls-a.controls)||(b.room-a.room));
                  if(candidates.length){
                    const x=candidates[0], before=x.el.scrollTop;
                    const step=Math.max(220,Math.round(x.el.clientHeight*.72));
                    x.el.scrollTop=Math.min(x.room,before+step);
                    x.el.dispatchEvent(new Event('scroll',{bubbles:true}));
                    return {moved:x.el.scrollTop>before+2,container:'form-container',position:`${Math.round(x.el.scrollTop)}/${Math.round(x.room)}`};
                  }
                  const root=document.scrollingElement||document.documentElement;
                  const room=Math.max(0,root.scrollHeight-innerHeight);
                  const before=window.scrollY||root.scrollTop||0;
                  if(before>=room-8) return {moved:false,container:'page',position:`${Math.round(before)}/${Math.round(room)}`};
                  const next=Math.min(room,before+Math.max(260,Math.round(innerHeight*.72)));
                  window.scrollTo({top:next,behavior:'instant'});
                  root.dispatchEvent(new Event('scroll',{bubbles:true}));
                  const after=window.scrollY||root.scrollTop||next;
                  return {moved:after>before+2,container:'page',position:`${Math.round(after)}/${Math.round(room)}`};
                }
                """
            ) or {}
            return dict(result)
        except Exception:
            return {"moved": False}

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

    @staticmethod
    def _value_matches_expected(
        field: DetectedField,
        current: str,
        expected: str,
    ) -> bool:
        """Compare a LIVE control value with the answer we just attempted.

        This deliberately does not depend on a second full-form extraction.
        React/Vue ATS forms can rebuild wrappers after every keystroke while the
        actual input already contains the correct value.
        """
        current = str(current or "").strip()
        expected = str(expected or "").strip()
        if not current or not expected:
            return False

        if field.kind == "file":
            # The DOM only ever shows the basename of an upload, so a
            # full local path can never equal it.
            slash = chr(92)
            return (
                PurePath(current.replace(slash, "/")).name.casefold()
                == PurePath(expected.replace(slash, "/")).name.casefold()
            )

        if field.kind == "tel":
            # Static comparison is intentionally strict. A local 537... value
            # is only acceptable when the instance-level verifier has confirmed
            # a sibling Türkiye/+90 selector.
            return FormEngine._phone_value_matches_expected(
                current, expected, allow_local=False
            )

        if field.kind == "number":
            try:
                left = float(current.replace(",", "."))
                right = float(expected.replace(",", "."))
                return abs(left - right) < 1e-9
            except ValueError:
                return False

        if field.kind in {"select", "combobox", "radio", "checkbox", "checkbox_group"}:
            if semantically_equivalent(current, expected):
                return True
            if field.options:
                have = find_option(current, field.options)
                want = find_option(expected, field.options)
                if have is not None and want is not None:
                    return normalize_text(have) == normalize_text(want)
            expected_country = canonical_country_option(expected)
            if expected_country and expected_country == canonical_country_option(current):
                return True
            # A LOCATION CHOOSER ANSWERS IN ITS OWN CANONICAL FORM.
            #
            # Ashby's Location typeahead was asked for "Istanbul" and committed
            # "Istanbul, Türkiye" -- its own spelling of the same place. The
            # verifier called that "exact structured state did not commit",
            # the engine cleared the field and retried, and a required control
            # that had been answered correctly ended the application.
            #
            # A COMMA is the separator these widgets use for hierarchy
            # (City, Country / City, State, Country). Nothing else is accepted
            # here: a dash separates the clauses of a sentence-like option
            # ("EU citizen - no need to for work permit"), and loosening that
            # is how an application claims a status it does not hold.
            if "," in current:
                head = current.split(",", 1)[0].strip()
                if head and normalize_text(head) == normalize_text(expected):
                    return True
            return normalize_text(current) == normalize_text(expected)

        # Identity / ordinary textual controls.
        #
        # SİSTEM DEĞİŞİKLİĞİ: burada eskiden yalnızca katı normalize-eşitlik
        # vardı. Workday/SuccessFactors gibi ATS'lerin custom ülke/dil
        # seçicileri "text" olarak sınıflanabildiği için, AI'ın doğru verdiği
        # ve tarayıcıda GÖRÜNEN "Türkiye" cevabı "Turkey" beklendiğinde
        # reddediliyordu: aynı cevap select dalında kabul, text dalında red.
        # Doğrulama artık kontrolün tipine göre farklı davranmıyor.
        if field.kind in {
            "text", "email", "url", "password", "textarea", "date"
        }:
            if normalize_text(current) == normalize_text(expected):
                return True
            # A date control writes the day back in its own format.
            if field.kind == "date" and _same_calendar_date(current, expected):
                return True
            # Ülke/dil/evet-hayır eşdeğerleri her tipte geçerli olmalı.
            if semantically_equivalent(current, expected):
                return True
            expected_country = canonical_country_option(expected)
            if expected_country and expected_country == canonical_country_option(current):
                return True
            # Widget seçilen değeri "Türkiye (+90)" gibi süsleyebilir.
            # DİKKAT: düz substring kabulü "Yigit" -> "Yigit Tuncay Ozdemir"
            # eşleşmesine izin verirdi ve Ad alanına Tam Ad yazılmasını
            # yakalayan korumayı yok ederdi. Bu yüzden yalnızca ARTAKALANDA
            # HARF YOKSA kabul edilir: "(+90)" süstür, "Tuncay Ozdemir" değil.
            if field.kind in {"text", "textarea"}:
                norm_current = normalize_text(current)
                norm_expected = normalize_text(expected)
                if len(norm_expected) >= 4 and norm_expected in norm_current:
                    residue = norm_current.replace(norm_expected, " ", 1)
                    if not re.search(r"[a-z]", residue):
                        return True
            return False

        return semantically_equivalent(current, expected) or (
            normalize_text(current) == normalize_text(expected)
        )

    def _live_control_state(self, field: DetectedField) -> dict:
        """Read the exact control that fill_field() just targeted.

        ``data-eaa-field`` lives on the actionable DOM node. Reading that node
        directly avoids stale label/fingerprint/container matching after React
        rerenders. No network/model call is involved.
        """
        try:
            target = self._scope.locator(
                f'[data-eaa-field="{field.key}"]'
            ).first
            if not target.count():
                return {}
            return target.evaluate(
                r"""
                (node, kind) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const tag=String(node.tagName||'').toLowerCase();
                  const type=String(node.type||'').toLowerCase();
                  const role=String(node.getAttribute?.('role')||'').toLowerCase();

                  // A MULTISELECT KEEPS ITS ANSWER BESIDE THE INPUT.
                  //
                  // Workday's Country Phone Code is a bare
                  // <input placeholder="Search"> -- not list-like by any
                  // marker -- and its committed answer is a chip. Reading only
                  // node.value said the control was empty, the receipt was
                  // judged unaccepted, and the ordered pass answered it again
                  // from its LABEL, which at that moment read "Phone Number":
                  // the applicant's subscriber number was typed into the
                  // country-code box on a page that was already complete.
                  //
                  // The walk stops before an ancestor that holds a second
                  // control, so a neighbour's chip is never read as this
                  // control's answer -- Phone Number sits directly below.
                  const committedChip = el => {
                    const CHOSEN='[data-automation-id*="selectedItem" i],'
                      +'[class*="selectedItem" i],[class*="selected-item" i],'
                      +'[class*="multiValue" i],[class*="selection-item" i]';
                    let owner=el;
                    for(let depth=0; depth<5 && owner; depth++, owner=owner.parentElement){
                      if(depth>0){
                        let others=0;
                        for(const other of (owner.querySelectorAll?.('input,select,textarea')||[])){
                          if(other!==el) others++;
                        }
                        if(others) break;
                      }
                      const chips=[];
                      for(const chip of (owner.querySelectorAll?.(CHOSEN)||[])){
                        const t=clean(chip.innerText||chip.textContent||'');
                        if(t && !chips.includes(t)) chips.push(t);
                      }
                      if(chips.length) return chips.join('||');
                    }
                    return '';
                  };

                  let value='';
                  if(type==='checkbox'){
                    value=node.checked ? 'Yes' : '';
                  }else if(type==='radio'){
                    // THE WORDS ARE THE ANSWER; `value` IS TRANSPORT.
                    //
                    // Infoniqa's Sex radios carry
                    // value="PMPxXPADRSEXxADRSEXIDx0000000001" and say "male"
                    // only in their <label for>, exactly as Workday's carry
                    // value="true"/"false". Reading `value` first meant the
                    // engine could never confirm the option it had just
                    // clicked, and a correctly answered required field ended
                    // the application.
                    const readable = el => {
                      if (!el) return '';
                      let named = '';
                      if (el.id) {
                        try {
                          named = clean(
                            document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.innerText
                          );
                        } catch (_) { named = ''; }
                      }
                      return clean(
                        named
                        || el.getAttribute?.('aria-label')
                        || el.closest?.('label')?.innerText
                        || ''
                      );
                    };
                    let checked = null;
                    if(node.name){
                      const esc=CSS.escape(node.name);
                      checked=document.querySelector(
                        `input[type="radio"][name="${esc}"]:checked`
                      );
                    }else if(node.checked){
                      checked=node;
                    }
                    value=clean(readable(checked) || checked?.value || '');
                  }else if(tag==='select'){
                    const opt=node.options?.[node.selectedIndex];
                    value=clean(opt?.text||opt?.value||node.value||'');
                  }else if(type==='file'){
                    value=clean(node.files?.[0]?.name||'');
                  }else{
                    const listLike = role==='combobox'
                      || node.getAttribute?.('aria-haspopup')==='listbox'
                      || tag==='button';
                    // V99: same opaque-value rule as selectedValueFor(). A
                    // Workday <button value=GUID>Turkiye</button> must read as
                    // "Turkiye", otherwise the value we just committed cannot
                    // be verified and the field is answered repeatedly.
                    const rawValue=clean(node.value);
                    const opaqueValue=/^[0-9a-f]{16,}$/i.test(rawValue)
                      || /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(rawValue);
                    const displayText=clean(node.innerText||node.textContent||'');
                    const preferDisplay=(tag==='button'||opaqueValue)&&displayText;
                    value=clean(
                      (preferDisplay ? displayText : '')
                      || node.value
                      || node.getAttribute?.('aria-valuetext')
                      || node.getAttribute?.('data-value')
                      || (listLike ? (node.innerText||node.textContent||'') : '')
                      || (node.isContentEditable ? node.innerText : '')
                      || ''
                    );
                    if(!value) value=committedChip(node);
                    if(listLike){
                      // Prefer an actually-selected/active option from the
                      // ARIA-owned listbox. This survives Workday/React rerenders
                      // where the actionable button/input itself stores no value.
                      const ownedIds=clean(
                        `${node.getAttribute?.('aria-controls')||''} ${node.getAttribute?.('aria-owns')||''}`
                      ).split(' ').filter(Boolean);
                      let selectedText='';
                      for(const id of ownedIds){
                        const owned=document.getElementById(id);
                        const selected=owned?.querySelector?.(
                          '[aria-selected="true"],[data-selected="true"],[data-state="checked"],[data-state="selected"]'
                        );
                        selectedText=clean(selected?.innerText||selected?.textContent||'');
                        if(selectedText) break;
                      }
                      const activeId=node.getAttribute?.('aria-activedescendant');
                      if(!selectedText && activeId){
                        const active=document.getElementById(activeId);
                        selectedText=clean(active?.innerText||active?.textContent||'');
                      }
                      if(selectedText) value=selectedText;

                      // Some frameworks render the chosen display in a sibling
                      // value node (Workday promptInput, React single-value, ...).
                      if(!value){
                        const wrap=node.closest?.(
                          '[data-automation-id],[role=group],[class*=field i],div'
                        );
                        const candidates=wrap?.querySelectorAll?.(
                          '[data-automation-id*="selected" i],'
                          +'[data-automation-id*="value" i],'
                          +'[data-automation-id="promptInput"],'
                          +'[data-testid*="selected" i],'
                          +'[class*="selected-value" i],'
                          +'[class*="single-value" i]'
                        ) || [];
                        for(const candidate of candidates){
                          if(candidate.closest?.('[role="listbox"],[role="menu"]')) continue;
                          const text=clean(candidate.value||candidate.innerText||candidate.textContent||'');
                          if(text){ value=text; break; }
                        }
                      }
                    }
                  }

                  // Exact committed-state ledger.  Wrapper innerText is never
                  // enough: it also contains every available option and is the
                  // source of the Sonstige/Indeed duplicate-chip false proof.
                  const optionText=el=>{
                    if(!el) return '';
                    if(el.id){
                      const lab=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                      if(lab) return clean(lab.innerText||lab.textContent||'');
                    }
                    // A wrapping <label> names it too, and so does
                    // aria-labelledby. Only the label[for] lookup was tried.
                    const own=el.closest?.('label');
                    if(own){
                      const wrapped=clean(own.innerText||own.textContent||'');
                      if(wrapped) return wrapped;
                    }
                    const by=clean(el.getAttribute?.('aria-labelledby'));
                    if(by){
                      const named=by.split(/\s+/).map(id=>document.getElementById(id))
                        .filter(Boolean).map(n=>clean(n.innerText||n.textContent||''))
                        .filter(Boolean).join(' ');
                      if(named) return named;
                    }
                    const clone=el.cloneNode?.(true);
                    clone?.querySelectorAll?.('button,svg,[aria-label*="remove" i],[aria-label*="delete" i]').forEach(x=>x.remove());
                    const spoken=clean(
                      el.getAttribute?.('aria-label')
                      || clone?.innerText || clone?.textContent || ''
                    );
                    if(spoken) return spoken;
                    // AN OPAQUE VALUE IS TRANSPORT, NOT AN ANSWER.
                    //
                    // Infoniqa's Sex radios carry
                    // value="PMPxXPADRSEXxADRSEXIDx0000000001" and say "male"
                    // only in their <label for>. When that lookup misses this
                    // handed back the machine id, so a correctly clicked radio
                    // verified as "exact structured state did not commit" and
                    // a finished application stopped for manual help. Saying
                    // nothing is honest; saying the id is not.
                    const raw=clean(el.value||'');
                    const opaque=raw.length>=12 && !/\s/.test(raw)
                      && /[0-9]/.test(raw) && /[A-Za-z]/.test(raw);
                    return opaque ? '' : raw;
                  };
                  const selectedValues=[];
                  const push=v=>{v=clean(v);if(v&&!selectedValues.includes(v))selectedValues.push(v);};
                  // V106 GROUP ANCHOR.
                  //
                  // A radio/choice/checkbox group keys its CONTAINER with
                  // data-eaa-field and tags each member with
                  // data-eaa-<kind>-group = that same key. This reader looked
                  // for the group attribute on the node it was handed - but the
                  // node IS the container, which never carries one. groupKey
                  // was therefore always empty, the branch never ran, and a
                  // visibly selected answer read back as
                  //   value= selected=[]
                  // ...so every native radio question stopped for manual help.
                  //
                  // The container's own key is what the members point at, and
                  // data-eaa-radio-group (native radios) has to be queried too:
                  // only choice-group was, so native groups were missed twice.
                  const groupKey=node.getAttribute?.('data-eaa-checkbox-group')
                    ||node.getAttribute?.('data-eaa-choice-group')
                    ||node.getAttribute?.('data-eaa-radio-group')
                    ||node.getAttribute?.('data-eaa-field')||'';
                  const groupMembers=key=>{
                    const esc=CSS.escape(key);
                    return [...document.querySelectorAll(
                      `[data-eaa-checkbox-group="${esc}"],`
                      +`[data-eaa-choice-group="${esc}"],`
                      +`[data-eaa-radio-group="${esc}"]`
                    )];
                  };
                  const memberOn=el=>el.matches?.('input')
                    ? Boolean(el.checked)
                    : el.getAttribute?.('aria-checked')==='true'
                      ||el.getAttribute?.('aria-pressed')==='true'
                      ||el.getAttribute?.('data-state')==='checked';
                  if((kind==='checkbox_group'||kind==='radio') && groupKey
                     && groupMembers(groupKey).length){
                    groupMembers(groupKey).forEach(el=>{
                      if(memberOn(el)) push(optionText(el));
                    });
                  }else if(tag==='select'){
                    [...(node.selectedOptions||[])].forEach(opt=>push(opt.text||opt.value));
                  }else if(type==='radio'){
                    if(node.name){
                      const checked=document.querySelector(`input[type="radio"][name="${CSS.escape(node.name)}"]:checked`);
                      if(checked) push(optionText(checked));
                    }else if(node.checked){ push(optionText(node)); }
                  }else if(type==='checkbox'){
                    if(node.checked) push('Yes');
                  }else if(kind==='combobox' || role==='combobox' || node.getAttribute?.('aria-haspopup')==='listbox'){
                    const ownedIds=clean(`${node.getAttribute?.('aria-controls')||''} ${node.getAttribute?.('aria-owns')||''}`).split(' ').filter(Boolean);
                    const roots=ownedIds.map(id=>document.getElementById(id)).filter(Boolean);
                    let owner=node;
                    for(let depth=0;owner&&depth<5;depth++,owner=owner.parentElement){
                      const explicit=owner.querySelector?.(
                        '[class*="single-value" i],[class*="singleValue" i],'
                        +'[data-testid*="single-value" i],[class*="multi-value" i],'
                        +'[class*="multiValue" i],[data-testid*="multi-value" i],'
                        +'[aria-selected="true"],[data-selected="true"],'
                        +'[data-state="selected"],[data-state="checked"]'
                      );
                      if(explicit){ roots.push(owner); break; }
                    }
                    for(const root of roots){
                      root.querySelectorAll?.(
                        '[aria-selected="true"],[data-selected="true"],'
                        +'[data-state="selected"],[data-state="checked"],'
                        +'[class*="single-value" i],[class*="singleValue" i],'
                        +'[data-testid*="single-value" i],[class*="multi-value" i],'
                        +'[class*="multiValue" i],[data-testid*="multi-value" i]'
                      ).forEach(el=>{
                        if(el.closest?.('[role="option"]') && el.getAttribute?.('aria-selected')!=='true') return;
                        push(optionText(el));
                      });
                    }
                  }

                  const explicitValue=clean(
                    node.getAttribute?.('aria-valuetext')
                    ||node.getAttribute?.('data-value')
                    ||node.getAttribute?.('data-selected-value')||''
                  );
                  const clickReceipt=clean(
                    node.getAttribute?.('data-eaa-selection-receipt')||''
                  );
                  if((kind==='combobox' || role==='combobox') && clickReceipt){
                    const norm=v=>clean(v).normalize('NFKD')
                      .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                    const actual=norm(value||explicitValue);
                    const receipt=norm(clickReceipt);
                    // The receipt is usable only while the same control still
                    // displays the option committed by the executor. A later
                    // user/framework change therefore invalidates it naturally.
                    if(actual && receipt && (
                      actual===receipt
                      ||(receipt.length>=4 && (actual.includes(receipt)||receipt.includes(actual)))
                    )) push(clickReceipt);
                  }
                  const multiple=Boolean(node.multiple)
                    ||node.getAttribute?.('aria-multiselectable')==='true'
                    ||selectedValues.length>1;
                  const committed=tag==='select' || type==='radio' || type==='checkbox'
                    ||selectedValues.length>0 || Boolean(explicitValue)
                    ||(tag==='button' && clean(node.innerText||node.textContent||''));

                  let nativeValid=true;
                  try { nativeValid=node.checkValidity(); } catch (_) {}
                  const ariaInvalid=node.getAttribute?.('aria-invalid')==='true';
                  const validationMessage=clean(node.validationMessage||'');

                  // WHO IS THIS, REALLY? data-eaa-field is stamped during
                  // extraction and a framework rerender can move it: Workday
                  // replaced the First Name input, the marker landed
                  // elsewhere, and this probe answered with THAT control's
                  // value -- "already written correctly" for a box the form
                  // then rejected as empty. The caller compares this identity
                  // against the field it thinks it is holding.
                  const identity=clean([
                    node.getAttribute?.('aria-label'),
                    node.getAttribute?.('data-automation-label'),
                    node.id ? document.querySelector(
                      `label[for="${CSS.escape(node.id)}"]`
                    )?.innerText : '',
                    node.closest?.('label')?.innerText,
                    node.getAttribute?.('placeholder'),
                    node.getAttribute?.('name'),
                    node.getAttribute?.('data-automation-id'),
                    node.id,
                  ].filter(Boolean).join(' | '));

                  return {
                    value,
                    tag,
                    type,
                    role,
                    identity,
                    valid:Boolean(nativeValid && !ariaInvalid),
                    // Reported apart so the caller can tell the BROWSER's
                    // verdict from the framework's own bookkeeping.
                    nativeValid:Boolean(nativeValid),
                    ariaInvalid:Boolean(ariaInvalid),
                    validationMessage,
                    selectedValues,
                    selectedCount:selectedValues.length,
                    multiple,
                    committed:Boolean(committed),
                  };
                }
                """,
                str(field.kind),
            ) or {}
        except Exception:
            return {}

    def _live_state_is_this_field(
        self, field: DetectedField, state: dict
    ) -> bool:
        """Does the node the probe read still belong to THIS field?

        ``data-eaa-field`` is stamped during extraction and a rerender can
        move it. On a live Workday form the First Name input was replaced, the
        marker ended up on another control, and the probe reported that
        control's value as First Name's -- so the engine logged
        "already written correctly", never typed anything, and Workday
        rejected the step with Given Name and Family Name still empty.

        A missing identity is not treated as a mismatch: plenty of honest
        controls carry no label of their own. Only a POSITIVE contradiction
        counts.
        """
        identity = normalize_text(str(state.get("identity") or ""))
        if not identity:
            return True
        label = normalize_text(str(field.label or ""))
        if not label or len(label) < 4:
            return True
        if label in identity or identity in label:
            return True

        # ONLY a positive contradiction counts, and only between two things
        # that both name a known fact. A control identified as
        # "candidateIsPreviousWorker | previousWorker--candidateIsPrevious" is
        # a machine id, not a label: it shares no word with "Have you
        # previously worked at Flex?" and yet it IS that control. Refusing it
        # blocked the answer three times in a row and stopped the run -- worse
        # than the false confirmation this guard exists to catch.
        from types import SimpleNamespace

        def semantic_of(text: str) -> str:
            return self._semantic_profile_kind(
                SimpleNamespace(
                    label=text, context_text="", kind=str(field.kind or "text"),
                    options=[],
                )
            )

        own_semantic = semantic_of(str(field.label or ""))
        live_semantic = semantic_of(str(state.get("identity") or ""))
        if not own_semantic or not live_semantic or own_semantic == live_semantic:
            return True
        print(
            f"      ! {field.label}: canlı kontrol başka bir alana ait "
            f"({str(state.get('identity') or '')[:60]}); değer güvenilmez"
        )
        obs.event(
            "field.identity_mismatch",
            level="WARNING",
            label=str(field.label or "")[:120],
            identity=str(state.get("identity") or "")[:160],
            value=str(state.get("value") or "")[:120],
        )
        return False

    def _settle_before_retype(
        self, field: DetectedField, answer: str
    ) -> tuple[bool, bool]:
        """Yeniden yazmadan önce kontrolün mevcut durumuna karar ver.

        Dönüş: (kabul_edildi, temizlendi)

        İki ayrı zarar var ve ikisi de yalnızca burada önlenebilir:

        1) Widget yazdığımız değeri yeniden biçimlendirdiğinde katı eşleşme
           tutmuyor ve motor doğru cevabı yeniden yazıyor.
        2) Çoğu ATS input'u yeniden yazmada EKLEME yapıyor; sonuç iki kez
           yazılmış bozuk bir değer oluyor. Bu, doğrulamayı bir daha asla
           geçemeyecek bir duruma sokuyor: kalıcı hata.
        """
        state = self._live_control_state(field)
        if not state:
            return False, False
        if not self._live_state_is_this_field(field, state):
            # Read the wrong control: neither accept nor clear it. The caller
            # re-observes and tries again against a fresh extraction.
            return False, False
        current = str(state.get("value") or "").strip()
        if not current:
            return False, False
        if self._looks_like_placeholder(current):
            return False, False

        valid = bool(state.get("valid", True))
        message = str(state.get("validationMessage") or "").strip()

        # Anlamlı biçimde doğru mu? (Türkiye/Turkey, +90 537.. / +905377..)
        if self._value_matches_expected(field, current, answer):
            if valid and not message:
                print(f"      ~ {field.label}: zaten doğru yazılmış, yeniden yazılmıyor")
                return True, False

        # Telefon gibi biçimlendirilen alanlarda rakam karşılaştırması yeterli.
        if field.kind == "tel" or "phone" in normalize_text(field.label):
            if (
                self._phone_digits(current)
                and self._phone_digits(current) == self._phone_digits(answer)
                and valid
                and not message
            ):
                print(f"      ~ {field.label}: telefon zaten doğru, yeniden yazılmıyor")
                return True, False

        # Dolu ama farklı: eklemeli yazmayı önlemek için ÖNCE temizle.
        if field.kind in {
            "text", "email", "url", "tel", "number", "textarea", "date", "password"
        }:
            try:
                self._clear_text_control(field)
                return False, True
            except Exception:
                return False, False
        return False, False

    def _clear_text_control(self, field: DetectedField) -> None:
        """Metin kontrolünü gerçekten boşalt (React state dahil)."""
        locator = self.field_locator(field.key)
        locator.evaluate(
            r"""
            el => {
              const setter = Object.getOwnPropertyDescriptor(
                el.tagName === 'TEXTAREA'
                  ? window.HTMLTextAreaElement.prototype
                  : window.HTMLInputElement.prototype,
                'value'
              )?.set;
              if (setter) { setter.call(el, ''); } else { el.value = ''; }
              el.dispatchEvent(new Event('input', {bubbles:true}));
              el.dispatchEvent(new Event('change', {bubbles:true}));
            }
            """
        )

    def _live_field_matches(
        self,
        field: DetectedField,
        expected: str,
    ) -> bool:
        """Authoritative fast verification immediately after a fill operation."""
        if field.kind == "file":
            return self._file_evidence_present(field, expected)

        def state_matches(state: dict) -> bool:
            if not state:
                return False
            current = str(state.get("value") or "")
            selected_values = [
                str(item) for item in list(state.get("selectedValues") or [])
                if str(item).strip()
            ]
            if field.kind == "checkbox":
                wanted = normalize_text(expected) in {
                    "yes", "evet", "true", "1", "ja", "oui", "sim", "si", "checked"
                }
                checked = bool(selected_values) or normalize_text(current) in {
                    "yes", "true", "1", "checked"
                }
                return checked == wanted
            if field.kind in {"radio", "select", "combobox", "checkbox_group"}:
                if not bool(state.get("committed")):
                    return False
                if field.kind == "checkbox_group":
                    wanted = [
                        part.strip() for part in str(expected).split("||")
                        if part.strip()
                    ]
                    if len(selected_values) != len(wanted):
                        return False
                    return all(
                        any(
                            self._value_matches_expected(field, got, item)
                            for got in selected_values
                        )
                        for item in wanted
                    )
                # A single-choice control is proven only by exactly one
                # committed value. Wrapper text/current input text is not a
                # substitute for selection proof and duplicate chips are a
                # hard mismatch.
                if self._single_choice_field(field):
                    if len(selected_values) != 1:
                        # Several React/SME widgets expose the committed value on
                        # the combobox/button itself but never mark a detached list
                        # option aria-selected=true after the popup unmounts. The
                        # state reader's ``committed`` proof plus exact semantic
                        # value is authoritative; raw typed text alone is not.
                        if not selected_values and current:
                            return self._value_matches_expected(field, current, expected)
                        return False
                    return self._value_matches_expected(
                        field, selected_values[0], expected
                    )
                evidence = selected_values or [current]
                return any(
                    self._value_matches_expected(field, item, expected)
                    for item in evidence
                )
            if field.kind == "tel":
                try:
                    target = self.field_locator(field.key)
                    allow_local = bool(
                        target.count()
                        and self._phone_country_verified_near_target(target)
                    )
                except Exception:
                    allow_local = False
                return self._phone_value_matches_expected(
                    current, expected, allow_local=allow_local
                )
            return self._value_matches_expected(field, current, expected)

        state = self._live_control_state(field)
        # Same guard as _settle_before_retype: a value read from a control
        # that is no longer this field proves nothing about this field.
        if state and not self._live_state_is_this_field(field, state):
            return False
        if not state_matches(state):
            return False

        # Custom select/combobox widgets often keep aria-invalid=true until a
        # blur/close event even after the correct option is visibly selected.
        # Settle the UI once, then re-read the SAME live control before treating
        # that transient flag as a real validation failure.
        if not bool(state.get("valid", True)) and field.kind in {"select", "combobox"}:
            try:
                target = self.field_locator(field.key)
                if target.count():
                    try:
                        if str(target.get_attribute("aria-expanded") or "").casefold() == "true":
                            self.page.keyboard.press("Escape")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_live_field_matches")
                    try:
                        target.press("Tab")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_live_field_matches")
                    self.page.wait_for_timeout(90)
                    state2 = self._live_control_state(field)
                    if (
                        state_matches(state2)
                        and bool(state2.get("valid", True))
                    ):
                        return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_live_field_matches")

        # Real browser validation still wins. A correct-looking value with a
        # field-specific native validity failure must be repaired, not accepted.
        if not bool(state.get("valid", True)):
            # A FRAMEWORK'S aria-invalid IS NOT THE BROWSER'S VERDICT.
            #
            # Greenhouse marks Email required the moment the form is touched
            # and clears that flag only on its own next validation pass. The
            # box then held candidate@example.com, React's own state held it
            # too, checkValidity() was true -- and the run still declared the
            # field unrecoverable, spent three AI rounds on it and stopped for
            # manual intervention, twice.
            #
            # So: when the browser is satisfied and only the page's flag is
            # not, settle the control once and re-read it. If the value is
            # still what we wrote, the flag is stale. Genuine errors survive
            # this: checkValidity() failures return False as before, and the
            # page-level coverage gate still reads the visible error text.
            if not bool(state.get("nativeValid", True)):
                return False
            try:
                target = self.field_locator(field.key)
                if target.count():
                    try:
                        target.press("Tab")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_live_field_matches.settle")
                    self.page.wait_for_timeout(120)
                    state2 = self._live_control_state(field)
                    if state_matches(state2):
                        if bool(state2.get("valid", True)):
                            return True
                        obs.event(
                            "field.stale_aria_invalid_accepted",
                            label=str(field.label or "")[:120],
                            kind=str(field.kind or ""),
                        )
                        return True
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_live_field_matches.stale_invalid")
            return False
        return True

    def _fill_field_with_recovery(self, field: DetectedField, answer: str) -> None:
        """Attempt to fill+verify a field, retrying once with a fresh DOM read
        and a more conservative fallback strategy before giving up.

        This is the single choke point implementing "field error -> retry
        with alternative strategy -> if still impossible, mark appropriately"
        for the whole engine.
        """
        last_exc: Exception | None = None
        # combobox/select en kırılgan tipler (sanal liste, typeahead); tel ile
        # aynı denemeyi hak ediyorlar.
        attempt_limit = 3 if field.kind in {"tel", "combobox", "select"} else 2
        for attempt in range(attempt_limit):
            self._check_cancelled()
            try:
                target_field = field
                if attempt > 0:
                    # Re-read the field fresh: the DOM may have shifted, or a
                    # dependent control may have appeared/disappeared.
                    refreshed = self._verify_field(field)
                    if refreshed is not None:
                        target_field = refreshed
                    self.scroll_to_field(target_field.key)
                    self.page.wait_for_timeout(90)

                    # V97: YENİDEN YAZMADAN ÖNCE NE OLDUĞUNA BAK.
                    #
                    # Gözlenen davranış: motor doğru değeri yazıyor, widget onu
                    # yeniden biçimlendiriyor ("+905301234566" -> "+90 530 123
                    # 8736"), katı eşleşme tutmuyor ve motor TEKRAR yazıyor.
                    # Çoğu ATS input'u eklemeli davrandığı için sonuç bozuk
                    # oluyor ("+90 530 123 4567+905301234566").
                    #
                    # Bu yüzden: kontrol zaten anlamlı biçimde doluysa kabul et;
                    # doluysa ama farklıysa YAZMADAN ÖNCE TEMİZLE.
                    accepted, cleared = self._settle_before_retype(
                        target_field, str(answer)
                    )
                    if accepted:
                        return
                    if cleared:
                        self.page.wait_for_timeout(60)
                if target_field.kind == "file" and self._file_evidence_present(target_field, answer):
                    return
                self.fill_field(target_field, answer)
                if target_field.kind == "file":
                    # React uploaders often clear input.files immediately after
                    # a successful upload. Wait for the persisted filename so we
                    # do not try to upload the CV a second time.
                    for _ in range(12):
                        self._check_cancelled()
                        if self._file_evidence_present(target_field, answer):
                            return
                        self.page.wait_for_timeout(80)
                # Native text/date/number controls update synchronously in most
                # ATS frameworks.  Verify quickly first; the second recovery
                # attempt retains a longer settle window for custom widgets.
                if attempt > 0:
                    settle_ms = 220
                elif target_field.kind in {"text", "email", "tel", "url", "password", "number", "date", "textarea"}:
                    settle_ms = 70
                elif target_field.kind == "file":
                    settle_ms = 180
                else:
                    settle_ms = 120
                self.page.wait_for_timeout(settle_ms)

                # FIRST verification source: the exact live control we just
                # changed. V46 incorrectly relied on a complete form re-extract
                # here, so a React wrapper rerender could report the old empty
                # value even while the browser visibly contained Yigit/email/etc.
                if self._live_field_matches(target_field, str(answer)):
                    return

                if target_field.kind in {
                    "select", "combobox", "radio", "checkbox",
                    "checkbox_group", "number",
                }:
                    state = self._live_control_state(target_field)
                    raise RuntimeError(
                        "exact structured state did not commit: "
                        f"value={str(state.get('value') or '')[:100]} "
                        f"selected={list(state.get('selectedValues') or [])[:6]}"
                    )

                # SECOND source: semantic full-form extraction. Keep this for
                # custom controls whose actionable node stores the display value
                # elsewhere (complex radio/select/file widgets).
                matched = self._verify_field(target_field)
                if matched is not None and not self._field_effectively_answered(
                    matched, expected_answer=str(answer)
                ):
                    raise RuntimeError(matched.error or "alan dolu/seçili görünmedi")
                if matched is None:
                    raise RuntimeError("alan doğrulama sırasında DOM'da bulunamadı")
                return
            except Exception as exc:  # noqa: BLE001 - deliberately broad: any
                # field-level failure (bad selector, stale element, type
                # mismatch, validation rejection, etc.) must be contained here
                # rather than escaping and killing the job/run.
                last_exc = exc
                obs.event(
                    "field.attempt_failed",
                    level="WARNING",
                    field=str(field.key or ""),
                    kind=str(field.kind or ""),
                    label=str(field.label or "")[:160],
                    attempt=attempt + 1,
                    attempt_limit=attempt_limit,
                    answer=str(answer)[:120],
                    error_type=type(exc).__name__,
                    error=str(exc)[:300],
                )
                # A country write that FAILED can still have clobbered the
                # subscriber number on the way: the widget rewrites it the
                # moment its country changes, whether or not the change stuck.
                # The success path checks this too; failure must not skip it.
                try:
                    self._revalidate_phone_number_after(field)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_fill_field_with_recovery")
                stale = any(token in normalize_text(str(exc)) for token in (
                    "dom dan kayboldu", "domda bulunamadi", "alan dogrulama sirasinda dom",
                    "element is not attached", "stale element", "detached",
                ))
                if stale:
                    self._invalidate_dom_generation(
                        f"{field.label[:70] or field.kind} control was replaced"
                    )
                    if (
                        self._is_phone_dial_field_runtime(field)
                        and self._any_verified_turkey_phone_country()
                    ):
                        return
                if target_field.kind == "file":
                    try:
                        if self._file_step_transition_accepted(
                            target_field, answer
                        ):
                            print(
                                f"      [STEP-RECEIPT] {field.label}: upload "
                                "accepted; control moved to review/next step"
                            )
                            return
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_fill_field_with_recovery")
                continue
        # Every retry strategy is spent. This is the record that explains a
        # stalled application, so it carries the full control state, not just
        # the message.
        obs.error(
            "field.unrecoverable",
            exc=last_exc,
            field=str(field.key or ""),
            kind=str(field.kind or ""),
            label=str(field.label or "")[:160],
            required=bool(field.required),
            answer=str(answer)[:120],
            options=[str(o) for o in (field.options or [])][:30],
            attempts=attempt_limit,
        )
        raise _FieldUnrecoverable(str(last_exc)) from last_exc

    #: Menu items that reveal a real file input. A "+" tile on SuccessFactors
    #: opens a small menu and only then mounts the input; the tagged element the
    #: engine was holding is gone by that point.
    _UPLOAD_MENU_TEXT = (
        "upload from device", "upload from computer", "upload a file",
        "from device", "from computer", "browse", "choose file", "select file",
        "cihazdan yukle", "dosya sec", "vom gerat hochladen", "datei auswahlen",
        "telecharger depuis", "choisir un fichier", "subir desde", "elegir archivo",
    )

    def _recover_file_input(self, field: DetectedField, answer: str = ""):
        """Find a usable file input after the tagged one disappeared.

        Observed three times in one run against SuccessFactors::

            kind=file label='CV / Resume'  RuntimeError: Alan DOM'dan kayboldu.

        The "+" tile under "Upload a Resume" is not the input. Clicking it opens
        a menu ("Upload from Device") and the real ``input[type=file]`` is
        mounted only afterwards, so the element the extractor tagged is detached
        by the time the fill runs. Retrying by the same key can never succeed,
        which is why all three attempts failed identically.

        Recovery looks for any file input the answer is actually allowed into,
        rather than the one key that vanished. Hidden inputs are fine and are
        the normal case: ``set_input_files`` does not require visibility, and
        most ATS uploaders keep the real input off-screen behind a styled tile.
        """
        try:
            inputs = self._scope.locator('input[type="file"]')
            count = min(int(inputs.count()), 12)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_recover_file_input")
            return None
        if not count:
            return None

        wanted = Path(str(answer)) if answer else None
        fallback = None
        for index in range(count):
            candidate = inputs.nth(index)
            try:
                if not candidate.count():
                    continue
                accept = str(candidate.get_attribute("accept") or "").casefold().strip()
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_recover_file_input")
                continue
            if fallback is None:
                fallback = candidate
            # An uploader that declares `accept` is telling us which slot this
            # file belongs in. A CV must not land in the cover-letter input just
            # because that one came first in the DOM.
            if wanted is not None and accept:
                if self._file_allowed_by_accept(wanted, accept):
                    return candidate
                continue
            return candidate
        return fallback

    def _open_upload_menu(self) -> bool:
        """Click an "Upload from Device"-style menu item to mount a file input.

        Only used when no file input exists at all. The text filter is
        deliberately narrow and refuses anything that reads as submit/apply/
        delete: a stray click here would send a half-filled application.
        """
        try:
            result = self._scope.evaluate(
                r"""
                (wanted) => {
                  const NEVER = /(submit|apply|save|send|delete|remove|withdraw|cancel|sign\s*out|log\s*out)/i;
                  const vis = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                    return r.width > 4 && r.height > 4 && s.display !== 'none' &&
                           s.visibility !== 'hidden' && s.pointerEvents !== 'none';
                  };
                  const norm = s => (s || '').toLowerCase()
                      .normalize('NFKD').replace(/[̀-ͯ]/g, '')
                      .replace(/\s+/g, ' ').trim();
                  const nodes = [...document.querySelectorAll(
                    'button,a,[role="button"],[role="menuitem"],li,span,div')].filter(vis);
                  for (const el of nodes) {
                    const t = norm(el.innerText || el.textContent || el.getAttribute('aria-label'));
                    if (!t || t.length > 40 || NEVER.test(t)) continue;
                    if (wanted.some(w => t === w || t.includes(w))) {
                      el.click();
                      return {clicked: true, text: t.slice(0, 50)};
                    }
                  }
                  return {clicked: false};
                }
                """,
                list(self._UPLOAD_MENU_TEXT),
            ) or {}
            if bool(result.get("clicked")):
                obs.event("file.upload_menu_opened", text=str(result.get("text") or ""))
                print(f"      [FILE-MENU] açıldı: {result.get('text')}")
                self.page.wait_for_timeout(280)
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_upload_menu")
        return False

    def _relocate_field(self, field: DetectedField) -> DetectedField | None:
        """Find the same question again after the framework replaced its node.

        Extraction stamps ``data-eaa-field`` on the node it saw; a rerender
        throws that node away. Matching by fingerprint, then by operation
        identity, then by label+kind is exactly what ``_match_field`` already
        does for the ordered cursor -- it simply was never used on this path.
        """
        try:
            refreshed = self.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_relocate_field")
            return None
        match = self._match_field(refreshed, field)
        if field.dom_id:
            exact = [item for item in refreshed if item.dom_id == field.dom_id]
            if len(exact) == 1:
                match = exact[0]
        if match is None:
            return None
        # The key may well be the same one: extraction re-stamps
        # data-eaa-field on the NEW node, and that is exactly the recovery.
        # What matters is that the marker is on the page again.
        try:
            if not self._scope.locator(f'[data-eaa-field="{match.key}"]').first.count():
                return None
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_relocate_field")
            return None
        return match

    def _mark_deliberate_blank(self, field: DetectedField) -> None:
        """Record that leaving this optional question empty IS the answer.

        Infoniqa asks for a "Master´s degree" the applicant does not hold and
        offers an open "Additional Information" box. Two independent routes
        agreed both should be left alone -- and the coverage gate raised them
        anyway, because it exempted only optional FILE controls. The form was
        complete and correct, Next was blocked five rounds running, and the
        application ended unsent.

        Kept apart from `_deferred_operations`, which also collects fields the
        engine merely gave up on: those must still block, because nobody
        decided anything about them.
        """
        op_key = self._operation_key(field)
        self._deferred_operations.add(op_key)
        self._resolved_blank_operations.add(op_key)
        unresolved = getattr(self, "_unresolved_question_operations", None)
        if isinstance(unresolved, set):
            unresolved.discard(op_key)

    def _write_target_identity_ok(self, target: Locator, field: DetectedField) -> bool:
        """Is the node still carrying this field's stamp the SAME question?

        THE STAMP CAN OUTLIVE THE QUESTION. Ashby's location picker expands
        into City / Province-State / Country sub-inputs; when it collapsed, the
        node stamped for "Province / State" was gone and the stamp landed on
        the next input in the form -- the one that reads "By typing my legal
        name below, I certify...". The engine wrote "Istanbul" into a legal
        certification, reported it as filled, and nothing downstream disagreed:
        verification re-read the same wrong node and found exactly what it had
        just written.
        `_relocate_field` already exists for the opposite case (the stamp
        vanished). This is the same repair for the case where the stamp stayed
        and its meaning changed.
        Deliberately one-sided: a mismatch is only declared when BOTH the
        recorded and the live identity are present and disagree. A control with
        no id and no label of its own is written exactly as before.
        """
        if field.kind == "file":
            # File widgets swap their input by design; the recovery path above
            # owns that case.
            return True
        try:
            live = target.evaluate(
                r"""el=>{
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  let labelled='';
                  if(el.id){
                    const l=document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if(l) labelled=clean(l.innerText);
                  }
                  if(!labelled && el.closest && el.closest('label'))
                    labelled=clean(el.closest('label').innerText);
                  return {
                    dom_id: clean(el.id || el.getAttribute('data-automation-id')
                      || el.getAttribute('aria-describedby') || ''),
                    label: clean(labelled || el.getAttribute('aria-label') || ''),
                  };
                }"""
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_write_target_identity_ok")
            return True
        if not isinstance(live, dict):
            return True
        recorded_id = str(field.dom_id or "").strip()[:160]
        live_id = str(live.get("dom_id") or "").strip()[:160]
        if recorded_id and live_id:
            # THE ID IS THE IDENTITY. A node carrying the same id IS the same
            # control, and the label test below must not get a second opinion:
            # `label` here is the label the ENGINE settled on, which
            # `_repair_extracted_label` may have rewritten from a semantic hint.
            # Jobvite's consent select is #jv-country-select under a label that
            # reads "Location of Residence and Language:"; the repair pass named
            # it "Country", this guard then read the DOM label back, found no
            # overlap, and declared the engine's own control foreign. Relocation
            # re-found the same node, the same comparison failed again, and the
            # run stopped at "Alanin kimligi dogrulanamadi" every single time.
            return recorded_id == live_id
        # The label test is narrower than the id test on purpose. A question
        # recovered from surrounding prose (a toggle whose own caption is only
        # "Yes No") never matches its control's own label text, and declaring
        # THAT a drift would refuse to answer a question the engine had
        # correctly understood. So: only a short label the control could
        # plausibly own is compared, and never against an answer caption.
        recorded_label = normalize_text(field.label)
        live_label = normalize_text(str(live.get("label") or ""))
        if (
            recorded_label
            and live_label
            and len(recorded_label) <= 60
            and len(live_label) >= 4
            and live_label not in self._ANSWER_CAPTION_WORDS
            and recorded_label not in self._ANSWER_CAPTION_WORDS
            and recorded_label not in live_label
            and live_label not in recorded_label
        ):
            return False
        return True

    def fill_field(self, field: DetectedField, answer: str) -> None:
        target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
        if target.count() and not self._write_target_identity_ok(target, field):
            relocated = self._relocate_field(field)
            if relocated is None:
                raise RuntimeError(
                    "Alanın kimliği değişti ve yeniden bulunamadı; yazılmadı."
                )
            # No second guard pass on the relocated node. `_match_field`
            # identified this question on a freshly extracted DOM by
            # fingerprint, then operation identity, then label+kind -- that IS
            # the identity check, done against live data. Asking the stamp
            # comparison again just replayed the failure that sent us here and
            # turned every drift into an unrecoverable checkpoint.
            print(
                f"      [WRITE-GUARD] {str(field.label)[:44]}: işaret başka "
                f"kontrole kaymış; yeniden bulundu ({field.key} -> {relocated.key})"
            )
            obs.event(
                "field.write_target_drifted",
                level="WARNING",
                label=str(field.label or "")[:120],
                old_key=str(field.key or ""),
                new_key=str(relocated.key or ""),
            )
            field = relocated
            target = self._scope.locator(
                f'[data-eaa-field="{relocated.key}"]'
            ).first
            if not target.count():
                raise RuntimeError(
                    "Alanın kimliği doğrulanamadı; yanlış kontrole yazılmadı."
                )
        if not target.count():
            # A vanished file control is recoverable: the widget replaced it,
            # it did not disappear from the page. Every other kind is a genuine
            # rerender and keeps the original behaviour.
            recovered = None
            if field.kind == "file":
                recovered = self._recover_file_input(field, answer)
                if recovered is None and self._open_upload_menu():
                    recovered = self._recover_file_input(field, answer)
            if recovered is None:
                # A rerender replaces the node and takes data-eaa-field with
                # it, but the QUESTION is still on the page. onlyfy rebuilds
                # its notice-period radio group on every click: the retry
                # reported "the field vanished from the DOM", the run stopped
                # for manual intervention, and the very next pass answered the
                # same question on its first try.
                relocated = self._relocate_field(field)
                if relocated is None:
                    raise RuntimeError("Alan DOM'dan kayboldu.")
                print(
                    f"      [RERENDER] {str(field.label)[:44]}: kontrol "
                    f"yenilendi ({field.key} -> {relocated.key})"
                )
                obs.event(
                    "field.relocated_after_rerender",
                    label=str(field.label or "")[:120],
                    old_key=str(field.key or ""),
                    new_key=str(relocated.key or ""),
                )
                field = relocated
                target = self._scope.locator(
                    f'[data-eaa-field="{relocated.key}"]'
                ).first
                if not target.count():
                    raise RuntimeError("Alan DOM'dan kayboldu.")
            else:
                # ONLY A RECOVERED FILE INPUT IS ONE. These three lines sat
                # outside the branch, so a relocated TEXT field announced
                # "[FILE-RECOVER] Email: yeni file input bulundu" and then had
                # its freshly found target overwritten with None -- every
                # rerendered text box was written through a locator that did
                # not exist. Workday replaces the Phone Number input on blur,
                # which is how it surfaced.
                obs.event(
                    "file.input_recovered",
                    field=str(field.key or ""),
                    label=str(field.label or "")[:120],
                )
                print(
                    f"      [FILE-RECOVER] {str(field.label)[:44]}: "
                    "yeni file input bulundu"
                )
                target = recovered

        if field.kind in {"text", "email", "tel", "url", "password", "textarea", "number", "date"}:
            self._fill_textual(target, field, answer)
            return
        if field.kind == "file":
            path = Path(answer)
            if not path.exists():
                raise FileNotFoundError(path)
            accept = str(target.get_attribute("accept") or "").casefold().strip()
            if accept and not self._file_allowed_by_accept(path, accept):
                raise RuntimeError(
                    f"Dosya türü bu upload alanı tarafından kabul edilmiyor: {path.name}; accept={accept}"
                )
            target.set_input_files(str(path))
            return
        if field.kind == "checkbox":
            self._fill_checkbox(target, answer, field)
            return
        if field.kind == "select":
            live_options = list(field.options or [])
            if not live_options:
                try:
                    live_options = [
                        str(x) for x in target.locator("option").all_text_contents()
                        if str(x).strip()
                    ]
                except Exception:
                    live_options = []
            choice = find_option(answer, live_options)
            if choice is None:
                # Some libraries expose a native-looking field as a custom
                # select/combobox. Reuse the general option pipeline before AI.
                if self._select_virtualized_dropdown(
                    target,
                    answer=answer,
                    known_options=live_options,
                    phone_dial=self._is_phone_dial_field_runtime(field),
                ):
                    return
                # V66 country fallback for opaque custom/native surrogates:
                # if Turkey/Türkiye is genuinely absent, try a semantic Other
                # option instead of repeating the impossible country literal.
                intent = classify_intent(field.label, field.context_text, kind=field.kind, options=live_options)
                if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
                    if self._select_virtualized_dropdown(
                        target, answer="Other", known_options=live_options, phone_dial=False
                    ):
                        print(f"      [FORM-AGENT] country not listed -> selected Other for {field.label[:90]}")
                        return
                raise RuntimeError(
                    f"Select eşleşmedi: {answer}; seçenekler={live_options[:12]}"
                    + (f" ... (+{len(live_options)-12})" if len(live_options) > 12 else "")
                )
            # V101 HIDDEN NATIVE SELECT.
            #
            # Siemens (and other SuccessFactors-style forms) keep the real
            # <select class="... hidden-accessible" aria-hidden="true"> off
            # screen behind a visible autocomplete surrogate. Playwright's
            # actionability check can never pass on it, so every attempt burned
            # its full retry ladder -- the captured failure shows
            # "2 x waiting for element to be visible and enabled ... retrying
            # ... waiting 500ms" repeatedly before giving up on Nationality.
            #
            # When the control is not visible, skip straight to the native
            # value assignment below: it is what the widget actually listens
            # for, and it costs milliseconds instead of seconds.
            try:
                target_visible = bool(target.is_visible(timeout=200))
            except Exception:
                target_visible = False

            try:
                if not target_visible:
                    raise RuntimeError("hidden native select; using direct assignment")
                target.select_option(label=choice, timeout=1500)
            except Exception:
                try:
                    if not target_visible:
                        raise RuntimeError("hidden native select; using direct assignment")
                    target.select_option(value=choice, timeout=1500)
                except Exception:
                    # Styled ATS widgets often keep the real <select> hidden and
                    # render a visible surrogate. Playwright actionability can
                    # reject the hidden element even though setting its native
                    # value + dispatching input/change is exactly what the widget
                    # listens for. Keep this deterministic and option-bounded.
                    applied = self._scope.evaluate(
                        r"""
                        ({key, wanted}) => {
                          const node = document.querySelector(`[data-eaa-field="${CSS.escape(key)}"]`);
                          if (!node || node.tagName !== 'SELECT') return false;
                          const norm = value => String(value || '').normalize('NFKD')
                            .replace(/[\u0300-\u036f]/g, '').toLowerCase().trim();
                          const option = [...node.options].find(opt => norm(opt.text) === norm(wanted));
                          if (!option) return false;
                          node.value = option.value;
                          option.selected = true;
                          node.dispatchEvent(new Event('input', {bubbles:true}));
                          node.dispatchEvent(new Event('change', {bubbles:true}));
                          return true;
                        }
                        """,
                        {"key": field.key, "wanted": choice},
                    )
                    if not applied:
                        raise
            return
        if field.kind == "radio":
            self._fill_radio(field, answer)
            return
        if field.kind == "checkbox_group":
            self._fill_checkbox_group(field, answer)
            return
        if field.kind == "combobox":
            self._fill_combobox(target, field, answer)
            return
        raise RuntimeError(f"Desteklenmeyen alan türü: {field.kind}")

    @staticmethod
    def _file_allowed_by_accept(path: Path, accept: str) -> bool:
        if not accept:
            return True
        suffix = path.suffix.casefold()
        tokens = [token.strip().casefold() for token in accept.split(",") if token.strip()]
        if not tokens:
            return True
        if any(token in {"*/*", "application/*"} for token in tokens):
            return True
        ext_map = {
            ".pdf": {".pdf", "application/pdf"},
            ".doc": {".doc", "application/msword"},
            ".docx": {
                ".docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/msword",
            },
            ".jpg": {".jpg", ".jpeg", "image/jpeg", "image/*"},
            ".jpeg": {".jpg", ".jpeg", "image/jpeg", "image/*"},
            ".png": {".png", "image/png", "image/*"},
        }
        allowed = ext_map.get(suffix, {suffix})
        return any(token in allowed for token in tokens)

    @staticmethod
    def _phone_prefix_selector_present_near_target(target: Locator) -> bool:
        """Detect a distinct dial-country control without trusting its value.

        Presence and correctness are separate facts.  A widget showing the UK
        flag still has a split prefix selector, so its subscriber input must not
        receive ``90537...``.  Correctness continues to be verified independently
        by :meth:`_phone_country_verified_near_target`.
        """
        try:
            return bool(target.evaluate(
                r"""
                node => {
                  if(!node) return false;
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>1&&r.height>1&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const selectors=[
                    'select','button','[role="button"]','[role="combobox"]',
                    '[aria-haspopup="listbox"]','[class*="selected-flag" i]',
                    '[class*="flag-container" i]','[class*="selected-country" i]',
                    '[class*="country-selector" i]','[class*="dial-code" i]',
                    '[data-country-code]','[data-dial-code]'
                  ].join(',');
                  let current=node.parentElement;
                  for(let depth=0;current&&depth<7;depth++,current=current.parentElement){
                    const peers=[...current.querySelectorAll?.(selectors)||[]]
                      .filter(el=>el!==node && (visible(el)||el.tagName==='SELECT'));
                    for(const el of peers){
                      if(el.tagName==='SELECT'){
                        const opts=[...(el.options||[])];
                        const dialCount=opts.filter(o=>/\+\s*\d{1,4}\b/.test(clean(o.text))).length;
                        if(dialCount>=8) return true;
                      }
                      const evidence=clean([
                        el.className,el.innerText,el.getAttribute?.('aria-label'),
                        el.getAttribute?.('title'),el.getAttribute?.('data-country-code'),
                        el.getAttribute?.('data-dial-code')
                      ].filter(Boolean).join(' '));
                      if(/selected[-_ ]?flag|flag[-_ ]?container|selected[-_ ]?country|country[-_ ]?selector|dial[-_ ]?code|\biti\b/i.test(evidence)) return true;
                      if(/\+\s*\d{1,4}\b/.test(evidence)) return true;
                    }
                  }
                  return false;
                }
                """
            ))
        except Exception:
            return False

    def _phone_has_separate_prefix_selector(self, target: Locator) -> bool:
        """Return structural split state; cache only a verified Türkiye state."""
        verified = self._phone_country_verified_near_target(target)
        if verified:
            self._phone_country_ready = True
            return True
        if self._phone_country_ready:
            # React rerender or an earlier false-positive invalidated the cache.
            self._phone_country_ready = False
        return self._phone_prefix_selector_present_near_target(target)

    @staticmethod
    def _format_phone_for_widget(
        answer: str,
        *,
        split_prefix: bool,
        leading_zero: bool = False,
    ) -> str:
        digits = re.sub(r"\D", "", str(answer or ""))
        if not digits:
            return str(answer or "")

        # Canonical Turkish subscriber digits.
        if digits.startswith("90") and len(digits) >= 12:
            subscriber = digits[2:]
        elif digits.startswith("0") and len(digits) >= 11:
            subscriber = digits[1:]
        else:
            subscriber = digits[-10:] if len(digits) >= 10 else digits

        if split_prefix:
            return ("0" + subscriber) if leading_zero else subscriber
        return "+90" + subscriber

    def _phone_candidates_for_target(
        self,
        target: Locator,
        answer: str,
    ) -> list[str]:
        """Return deterministic phone formats in the site's most likely order."""
        split = self._phone_has_separate_prefix_selector(target)
        try:
            state = target.evaluate(
                r"""
                node => ({
                  placeholder: node.placeholder || '',
                  pattern: node.getAttribute('pattern') || '',
                  maxLength: Number(node.maxLength || 0),
                  minLength: Number(node.minLength || 0),
                  value: node.value || ''
                })
                """
            ) or {}
        except Exception:
            state = {}

        placeholder_digits = re.sub(
            r"\D", "", str(state.get("placeholder") or "")
        )
        pattern = str(state.get("pattern") or "")
        max_length = int(state.get("maxLength") or 0)

        # Turkish local examples like 0501 234 56 78 are a strong signal that
        # the widget expects the domestic trunk 0 after a separate +90 selector.
        zero_hint = (
            split
            and (
                (placeholder_digits.startswith("0") and len(placeholder_digits) >= 10)
                or max_length == 11
                or bool(re.search(r"\\?0.{0,6}\\d", pattern))
            )
        )

        local = self._format_phone_for_widget(
            answer, split_prefix=True, leading_zero=False
        )
        local_zero = self._format_phone_for_widget(
            answer, split_prefix=True, leading_zero=True
        )
        international = self._format_phone_for_widget(
            answer, split_prefix=False
        )
        international_digits = re.sub(r"\D", "", international)

        if split:
            ordered = (
                [local_zero, local, international_digits]
                if zero_hint
                else [local, local_zero, international_digits]
            )
        else:
            ordered = [international, international_digits, local_zero]

        result: list[str] = []
        for value in ordered:
            if value and value not in result:
                result.append(value)
        return result


    #: A box whose placeholder is the word "search" filters a list; it does not
    #: take free text. Workday gives its prompts no other clue at all.
    _SEARCH_PLACEHOLDERS = frozenset({
        "search", "ara", "arama", "aramak", "suche", "suchen", "rechercher",
        "recherche", "buscar", "busqueda", "cerca", "ricerca", "zoeken",
        "szukaj", "wyszukaj", "hledat", "sok", "sök", "søk", "haku", "hae",
        "otsi", "meklet", "paieska", "cauta", "keres", "search here",
        "type to search", "start typing", "search or select",
    })

    #: What a control tells us about a suggestion list it may open. Read once
    #: per decision; both the "should I hunt?" and the "should I stop?" checks
    #: below run off this same snapshot.
    _POPUP_SIGNAL_SCRIPT = (
        "el=>({role:String(el.getAttribute('role')||''),"
        "auto:String(el.getAttribute('aria-autocomplete')||''),"
        "haspopup:String(el.getAttribute('aria-haspopup')||''),"
        "expanded:String(el.getAttribute('aria-expanded')||''),"
        "cls:String(el.className||''),"
        "owns:String(el.getAttribute('aria-controls')||el.getAttribute('aria-owns')||''),"
        "multi:String(el.closest('[data-automation-id*=\"multiselect\" i],"
        "[class*=\"multiselect\" i],[class*=\"multi-select\" i]')?'1':''),"
        "placeholder:String(el.getAttribute('placeholder')||''),"
        "listbox:String((()=>{let n=el;for(let i=0;i<5&&n;i++,n=n.parentElement){"
        "if(n.querySelector?.('[role=\"listbox\"],[data-automation-id*=\"promptOption\" i],"
        "[data-automation-id=\"promptSearch\"]'))return '1';}return '';})())})"
    )

    def _control_advertises_popup(self, target: Locator) -> bool:
        """Does this control itself say it opens a suggestion list?

        One DOM round trip, shared by the two callers that used to make it
        separately: the decision to hunt for suggestions, and the decision to
        stop hunting once the first search came back empty.
        """
        try:
            attrs = target.evaluate(self._POPUP_SIGNAL_SCRIPT) or {}
        except Exception:
            return False
        if not isinstance(attrs, dict):
            return False
        placeholder = normalize_text(str(attrs.get("placeholder") or ""))
        return bool(
            attrs.get("auto")
            or attrs.get("multi")
            or attrs.get("listbox")
            or placeholder in self._SEARCH_PLACEHOLDERS
            or str(attrs.get("role") or "").casefold() == "combobox"
            or str(attrs.get("haspopup") or "").casefold() in {"listbox", "true", "menu"}
        )

    def _text_autocomplete_expected(self, target: Locator, field: DetectedField) -> bool:
        """True for text controls that require committing a popup suggestion."""
        semantic = self._semantic_profile_kind(field)
        label = normalize_text(field.label)
        intent = classify_intent(
            field.label,
            field.context_text,
            kind=field.kind,
            options=list(field.options or []),
        )
        searchable_intents = {
            "REFERRAL_SOURCE", "AREA_OF_INTEREST", "PREFERRED_LOCATION",
            "CURRENT_LOCATION", "LOCATION", "RESIDENCE_COUNTRY",
            "RESIDENCE_COUNTRY_DETAIL", "CITIZENSHIP_COUNTRY",
            "CITIZENSHIP_COUNTRY_DETAIL", "NATIONALITY",
            "EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME",
            "HIGHEST_EDUCATION", "EDUCATION_DISCIPLINE",
        }
        try:
            attrs = target.evaluate(self._POPUP_SIGNAL_SCRIPT) or {}
        except Exception:
            attrs = {}
        if semantic in {"first_name", "last_name", "full_name", "email", "phone", "linkedin"} and not (
            attrs.get("auto") or attrs.get("owns")
            or attrs.get("role") == "combobox"
            or attrs.get("haspopup") in {"listbox", "true"}
        ):
            # A sibling's listbox in the surrounding form does not turn a
            # plain identity input into a searchable picker.
            return False
        # A control that ADVERTISES a popup needs its suggestion committed,
        # whatever its label says. Workday's "Type to Add Skills" is a
        # multiselect that matched none of the intents above, so the engine
        # typed "Microsoft 365" into it, never picked the row that appeared,
        # and the widget still read "0 items selected" -- which the verifier
        # correctly rejected, after which the field was skipped entirely.
        # A Workday prompt advertises NOTHING: no role, no aria-haspopup, no
        # aria-controls, no aria-autocomplete. Read live off the Flex form, its
        # entire signature is placeholder="Search" plus a listbox that appears
        # in its container when clicked. Degree, Field of Study, Skills,
        # Languages and the phone country code are all that control, and all of
        # them were typed into and left uncommitted.
        placeholder = normalize_text(str(attrs.get("placeholder") or ""))
        search_placeholder = placeholder in self._SEARCH_PLACEHOLDERS
        advertises_popup = bool(
            attrs.get("auto")
            or attrs.get("multi")
            or attrs.get("listbox")
            or search_placeholder
            or str(attrs.get("role") or "").casefold() == "combobox"
            or str(attrs.get("haspopup") or "").casefold() in {"listbox", "true", "menu"}
        )
        if (
            semantic not in {"city", "state", "street_address"}
            and "location" not in label
            and intent not in searchable_intents
            and not advertises_popup
        ):
            return False
        hint = normalize_text(" ".join(str(attrs.get(k) or "") for k in attrs))
        # V108: AN INTENT IS NOT A POPUP.
        #
        # A plain <input type="text"> that advertises no listbox is answered by
        # typing the answer, full stop. Ashby asks citizenship in such a box;
        # NATIONALITY is in the searchable set, so the engine spent five
        # spellings of Türkiye and ~15s on a suggestion list that does not
        # exist, committed none of them, and left the value corrupted to 'T'
        # for the answer guard to repair.
        #
        # Location controls keep the old allowance: Lever's city box queries on
        # keystrokes and advertises nothing, and its answer is only real once a
        # row is picked. Every other searchable intent must show a popup
        # signal -- role, aria-autocomplete, a listbox, or a Search placeholder
        # (Workday's prompts) -- before the alias hunt is worth a second.
        return bool(
            advertises_popup
            or semantic in {"city", "state", "street_address"}
            or "location" in label
            or any(x in hint for x in ("autocomplete", "typeahead", "location", "select"))
        )

    #: Rows a suggestion list shows while it has nothing to offer yet.
    _DROPDOWN_PLACEHOLDER_RX = re.compile(
        r"^(loading|searching|please wait|working|no results?|no options?|"
        r"no items?|no data|keine (?:eintrage|einträge|ergebnisse)|"
        r"no matches?|nothing found|type to search|start typing|"
        r"aranyor|araniyor|yukleniyor|sonuc yok|sonuclar yok|"
        r"laden|suche|chargement|cargando|caricamento)\b",
        re.I,
    )

    def _real_dropdown_options(self) -> list[str]:
        """Visible suggestion rows, without the widget's own status rows."""
        try:
            rows = self._visible_dropdown_option_texts()
        except Exception:
            return []
        return [
            item for item in rows
            if str(item).strip()
            and not self._DROPDOWN_PLACEHOLDER_RX.match(normalize_text(item))
        ]

    def _wait_for_real_dropdown_options(self, budget_ms: int = 2400) -> list[str]:
        """Block until the suggestion list actually has entries, or time out.

        The whole point of this method: a network-backed city/location widget
        answers with a "Loading" row first. Treating that as "no options" and
        moving on is what left an uncommitted city in the box.
        """
        import time as _time

        deadline = _time.monotonic() + max(0.2, budget_ms / 1000.0)
        step = 80
        while _time.monotonic() < deadline:
            self._check_cancelled()
            options = self._real_dropdown_options()
            if options:
                return options
            self.page.wait_for_timeout(step)
            step = min(240, step + 40)
        return self._real_dropdown_options()

    def _autocomplete_search_terms(self, answer: str) -> list[str]:
        """Search strings to try, most specific first.

        Turkish forms are the reason for the folded variant: the profile holds
        "Istanbul" while the widget lists "Istanbul, TUR" next to a Turkish
        "Istanbul" spelled with a dotted capital I. Typing either spelling must
        end up selecting the same row.
        """
        terms: list[str] = []

        def add(value: str) -> None:
            text = str(value or "").strip()
            if text and text not in terms:
                terms.append(text)

        add(answer)
        # A Turkish widget lists "İstanbul" while the profile says "Istanbul";
        # the ASCII spelling matches no row there, so try the native one early.
        try:
            from app.external.local_engine.utils import turkish_spelling_variants

            for variant in turkish_spelling_variants(answer):
                add(variant)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_autocomplete_search_terms")
        for alias in self._dropdown_aliases(answer):
            add(alias)
        folded = normalize_text(answer)
        if folded:
            add(folded.title())
        first = re.split(r"[,/|]", str(answer or ""))[0].strip()
        add(first)
        for variant in (first, *terms[:1]):
            head = variant.split()[0] if variant.split() else ""
            if len(head) >= 4:
                add(head)
        return terms[:6]

    #: Keystroke pacing for a search box: slow enough that a per-key handler
    #: and its debounce both get to run before the next key lands, cheap enough
    #: that a 13-character city costs 0.7s.
    AUTOCOMPLETE_KEY_DELAY_MS = 55

    #: Whole-field ceiling for the spelling ladder. Each spelling costs a
    #: keystroke burst plus a wait for rows, so an unanswerable widget must
    #: not be allowed to spend a minute proving it.
    AUTOCOMPLETE_TOTAL_BUDGET_MS = 12000

    #: Above this length only the tail is typed. A 60-character street address
    #: does not need 60 key events to make a search box query: the widget reads
    #: the input's whole value when the last keystroke lands.
    AUTOCOMPLETE_FULL_TYPE_MAX = 16
    AUTOCOMPLETE_TAIL_KEYS = 3

    @classmethod
    def _split_search_term(cls, term: str) -> tuple[str, str]:
        """Split into (assigned head, typed tail)."""
        text = str(term or "")
        if len(text) <= cls.AUTOCOMPLETE_FULL_TYPE_MAX:
            return "", text
        cut = len(text) - cls.AUTOCOMPLETE_TAIL_KEYS
        return text[:cut], text[cut:]

    def _type_keystrokes(self, target: Locator, text: str) -> bool:
        """Send ``text`` as real key events, whatever the Playwright vintage."""
        for method in ("press_sequentially", "type"):
            action = getattr(target, method, None)
            if action is None:
                continue
            try:
                action(text, delay=self.AUTOCOMPLETE_KEY_DELAY_MS)
                return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, f"_type_keystrokes.{method}")
        return False

    def _type_search_term(self, target: Locator, field: DetectedField, term: str) -> bool:
        """Enter ``term`` as keystrokes and confirm the box really holds it.

        ``Locator.fill()`` assigns the value and dispatches a single ``input``
        event. A widget that queries on keystrokes never hears that, which is
        exactly why a pasted city produced no suggestion list on Lever while a
        typed one did: ``input#location-input`` searched, but only for text
        that arrived through the keyboard.
        """
        try:
            self._clear_text_control(field)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.clear")
        try:
            target.click(timeout=1500)
        except Exception:
            try:
                target.focus(timeout=800)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_type_search_term.focus")
                return False
        try:
            target.press("Control+A")
            target.press("Delete")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.select_all")

        head, tail = self._split_search_term(term)
        if head:
            try:
                target.fill(head, timeout=900)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_type_search_term.head")
        if not self._type_keystrokes(target, tail):
            self._restore_search_text(target, term)
            return False

        # A half-typed box searches for the wrong city. Restore the intended
        # text programmatically rather than leaving a truncated one behind.
        try:
            current = str(target.input_value(timeout=900) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_search_term.input_value")
            return True
        if normalize_text(current) == normalize_text(term):
            return True
        self._restore_search_text(target, term)
        return False

    def _restore_search_text(self, target: Locator, term: str) -> None:
        try:
            target.fill(term, timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_restore_search_text")

    def _nudge_autocomplete(self, target: Locator, term: str) -> bool:
        """Ask a silent search box to query again without changing its text.

        Deleting the last character and typing it back produces a fresh
        keydown/input/keyup triple. This is the "click once more" case: the
        box already reads the right city, but the widget never searched for it.
        """
        tail = str(term or "")[-1:]
        if not tail:
            return False
        try:
            target.click(timeout=1200)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_nudge_autocomplete.click")
        try:
            target.press("End")
            target.press("Backspace")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_nudge_autocomplete.backspace")
            return False
        self.page.wait_for_timeout(120)
        if self._type_keystrokes(target, tail):
            return True
        # The character never went back in; do not leave a truncated city.
        self._restore_search_text(target, term)
        return False

    def _submit_search_term(self, target: Locator) -> bool:
        """Press Enter to make a silent prompt run its query.

        Workday's Skills prompt keeps showing the PREVIOUS search's rows until
        the box is submitted: observed live on the Flex form, where typing a
        new term left the old results on screen and one Enter replaced them.
        Enter here only asks the widget to search -- it selects nothing, and
        the caller still has to pick a row from what comes back.
        """
        try:
            target.press("Enter", timeout=900)
            self.page.wait_for_timeout(160)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_submit_search_term")
            return False

    def _commit_text_autocomplete(self, target: Locator, field: DetectedField, answer: str) -> bool:
        """Type a location, WAIT for the suggestion list, then pick a real row.

        V104. Every attempt now types its term as real keystrokes, the first
        one included. Before this, attempt #0 trusted the ``fill()`` the caller
        had already done and then waited 2.4s for a list the widget had never
        been asked to build -- Lever's location box queries on keystrokes, so
        the assigned value produced no suggestions and an unselected city was
        left behind (``Current location: alan dolu/secili gorunmedi``).
        """
        if not self._text_autocomplete_expected(target, field):
            return False

        import time as _time

        deadline = _time.monotonic() + (self.AUTOCOMPLETE_TOTAL_BUDGET_MS / 1000.0)
        terms = self._autocomplete_search_terms(answer)
        # A PLAIN BOX HAS NO SECOND SPELLING TO OFFER.
        #
        # City/State/street and anything labelled "location" enter this loop on
        # their label alone, because Lever's city box really does query on
        # keystrokes while advertising nothing. Jobvite's City is a bare
        # <input type="text">: the engine typed Istanbul, waited 2.4s, nudged,
        # pressed Enter into a form with a Submit button, waited again, then did
        # the whole thing over for 'Istanbul' and two more spellings -- twelve
        # seconds and an unrelated Enter keystroke to learn what the first
        # search already knew. When nothing on the control advertises a popup,
        # one empty search is the answer: the typed text stands.
        advertises = self._control_advertises_popup(target)
        for index, term in enumerate(terms):
            self._check_cancelled()
            if index and _time.monotonic() >= deadline:
                # Six spellings against a widget that offers nothing is a
                # minute of nothing. Leave the field to verification/repair.
                print(f"      [AUTOCOMPLETE] {field.label[:60]}: arama bütçesi doldu")
                break
            if index:
                print(f"      [AUTOCOMPLETE] {field.label[:60]}: '{term}' ile yeniden aranıyor")
            self._type_search_term(target, field, term)

            # A widget that advertises a popup is worth waiting on; one that
            # advertises nothing is only here because its LABEL says "city".
            # Lever's box answers in a few hundred ms, so 1.2s is a full
            # chance -- and on a plain <input> it is the whole cost of asking.
            options = self._wait_for_real_dropdown_options(
                (2400 if index == 0 else 1600) if advertises else 1200
            )
            # The box reads correctly but the widget never searched. Retype the
            # last character to fire its query once more. Worth one round on
            # the first spellings only; past those the list is simply empty.
            # Lever's box needs exactly this and advertises nothing, so the
            # nudge stays on both paths; it is what a plain-looking control
            # gets before we conclude it has no list to give.
            if not options and index < 2:
                if self._nudge_autocomplete(target, term):
                    options = self._wait_for_real_dropdown_options(
                        1600 if advertises else 1200
                    )
            # Still nothing: some prompts only query on Enter. Workday's Skills
            # box is one, and without this the engine reads the previous
            # search's rows -- or none at all -- and gives the field up.
            if not options and advertises and self._submit_search_term(target):
                options = self._wait_for_real_dropdown_options(1800)
            if not options:
                if not advertises:
                    print(
                        f"      [AUTOCOMPLETE] {field.label[:60]}: öneri listesi yok; "
                        "yazılan değer kabul edildi"
                    )
                    return False
                continue

            # A LIST THAT IS OPEN IS NOT A LIST THAT HAS SEARCHED.
            #
            # Workday's "How Did You Hear About Us?" opens on its TOP LEVEL --
            # Career Websites / Employee Referral / Job Sites -- and runs the
            # typed query only when Enter is pressed; LinkedIn then appears as
            # a row. The Enter was gated behind an EMPTY list, so a prompt that
            # answered with three categories looked like a real list missing
            # the answer: the engine tried every spelling of LinkedIn against
            # three category names and left the field unanswered.
            searched = False
            for _ in range(2):
                picked = self._pick_matching_option(target, answer, term, options)
                if picked is not None:
                    return picked
                if searched or not advertises or not self._submit_search_term(target):
                    break
                searched = True
                options = self._wait_for_real_dropdown_options(1800)
                if not options:
                    break
                print(
                    f"      [AUTOCOMPLETE] {field.label[:60]}: arama Enter ile "
                    f"çalıştırıldı; {len(options)} satır"
                )
        return False

    def _pick_matching_option(
        self, target: Locator, answer: str, term: str, options: list[str]
    ) -> bool | None:
        """Commit the row that answers the question, or None if none does.

        None means "these rows do not contain the answer" -- which is the
        caller's cue that the list may not have searched yet. False means a row
        matched but the widget refused to commit it.
        """
        aliases = [answer, term, *self._dropdown_aliases(answer)]
        if self._click_visible_dropdown_choice(target, answer, aliases):
            self.page.wait_for_timeout(110)
            if self._dropdown_choice_committed(target, answer):
                return True

        # The list is real but no alias matched exactly. Accept a row that
        # clearly contains the answer ("Istanbul, TUR" for "Istanbul").
        wanted = normalize_text(answer)
        contained = [
            item for item in options
            if wanted and wanted in normalize_text(item)
        ]
        if contained:
            choice = min(contained, key=len)
            if self._click_visible_dropdown_choice(target, choice, [choice]):
                self.page.wait_for_timeout(110)
                if self._dropdown_choice_committed(target, choice):
                    print(
                        f"      [AUTOCOMPLETE] {answer[:40]} -> "
                        f"listeden seçildi: {choice[:60]}"
                    )
                    return True
            return False
        return None

    def _fill_textual(self, target: Locator, field: DetectedField, answer: str) -> None:
        value = answer
        if field.kind == "tel":
            candidates = self._phone_candidates_for_target(target, answer)
            op_key = self._operation_key(field)
            candidate_index = min(
                self._phone_fill_attempts.get(op_key, 0),
                max(0, len(candidates) - 1),
            )
            value = candidates[candidate_index] if candidates else str(answer)
            self._phone_fill_attempts[op_key] = candidate_index + 1
            if candidate_index:
                print(
                    f"      ↻ {field.label}: deterministic phone format "
                    f"retry #{candidate_index + 1}"
                )
        if field.kind == "number":
            candidate = answer.strip().replace(",", ".")
            try:
                float(candidate)
            except ValueError as exc:
                # Do not silently type arbitrary text into a genuinely numeric
                # control. Classification has already protected email/tel/url/
                # date/postal fields; if a number still receives non-numeric
                # data, surface a contained field-level error so recovery can
                # retry or route the job to a manual checkpoint.
                raise ValueError(
                    f"Numeric field received a non-numeric answer: {field.label!r}"
                ) from exc
            value = candidate
        if field.kind == "date":
            input_type = (target.get_attribute("type") or "").casefold()
            placeholder = str(target.get_attribute("placeholder") or "")
            value = self._normalize_date(
                answer,
                input_type,
                placeholder=placeholder,
                label=field.label,
            )
        try:
            if target.get_attribute("aria-invalid") == "true":
                # Replaying the same DOM value is a no-op for some controlled
                # inputs. Make the repair an actual edit before filling it.
                target.fill("")
            target.fill(value)
        except Exception:
            target.click(force=True)
            target.press("Control+A")
            target.type(value)
        committed = False
        suggestion_pending = False
        if field.kind == "text":
            try:
                committed = self._commit_text_autocomplete(target, field, value)
                if committed:
                    print(f"      [AUTOCOMPLETE] committed suggestion: {field.label[:90]} -> {value}")
                else:
                    # V100: a still-open suggestion list means this control wants
                    # a CHOICE, not typed text. Pressing Tab here is what used to
                    # leave an unselected city behind, so report it instead and
                    # let verification/repair handle the field.
                    # Only a control that genuinely needs a popup choice may
                    # block the Tab. _visible_dropdown_option_texts() is
                    # DOCUMENT-WIDE, so on option-rich pages (Siemens) it saw a
                    # menu for plain First/Last Name fields too.
                    try:
                        suggestion_pending = bool(
                            self._text_autocomplete_expected(target, field)
                            and self._visible_dropdown_option_texts()
                        )
                    except Exception:
                        suggestion_pending = False
                    if suggestion_pending:
                        print(
                            f"      [AUTOCOMPLETE] {field.label[:70]}: öneri listesi açık ama "
                            "seçilemedi; alan onaylanmadı"
                        )
            except Exception:
                committed = False
        try:
            if not committed and not suggestion_pending:
                target.press("Tab")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_fill_textual")
        self.page.wait_for_timeout(80)
        target.evaluate("el => new Promise(resolve => requestAnimationFrame(() => resolve(true)))")

    @staticmethod
    def _normalize_date(
        value: str,
        input_type: str,
        *,
        placeholder: str = "",
        label: str = "",
    ) -> str:
        value = value.strip()
        months = {
            "january": "01", "february": "02", "march": "03", "april": "04",
            "may": "05", "june": "06", "july": "07", "august": "08",
            "september": "09", "october": "10", "november": "11", "december": "12",
        }
        normalized = normalize_text(value)
        match = re.fullmatch(r"([a-z]+)\s+(\d{4})", normalized)
        if match and match.group(1) in months:
            year = match.group(2)
            month = months[match.group(1)]
            hint_raw = f"{placeholder} {label}".casefold()
            if input_type == "month":
                return f"{year}-{month}"
            if re.search(r"mm\s*[/.-]\s*yyyy", hint_raw):
                return f"{month}/{year}"
            if re.search(r"yyyy\s*[/.-]\s*mm", hint_raw):
                return f"{year}-{month}"
            return f"{year}-{month}-01"

        iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
        if iso:
            year, month, day = iso.groups()
            if input_type == "month":
                return f"{year}-{month}"
            if input_type == "date":
                return f"{year}-{month}-{day}"
            hint_raw = f"{placeholder} {label}".casefold()
            if re.search(r"mm\s*[/.-]\s*dd\s*[/.-]\s*yyyy", hint_raw):
                return f"{month}/{day}/{year}"
            if re.search(r"dd\s*[/.-]\s*mm\s*[/.-]\s*yyyy", hint_raw):
                return f"{day}/{month}/{year}"
            return value

        slash = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", value)
        if slash:
            first, second, year = slash.groups()
            hint_raw = f"{placeholder} {label}".casefold()
            if re.search(r"mm\s*[/.-]\s*dd\s*[/.-]\s*yyyy", hint_raw):
                month, day = first, second
            elif re.search(r"dd\s*[/.-]\s*mm\s*[/.-]\s*yyyy", hint_raw):
                day, month = first, second
            elif int(first) > 12 and int(second) <= 12:
                day, month = first, second
            elif int(second) > 12 and int(first) <= 12:
                month, day = first, second
            else:
                if input_type not in {"date", "month"}:
                    return value
                day, month = first, second

            if input_type == "month":
                return f"{year}-{month}"
            if input_type == "date":
                return f"{year}-{month}-{day}"
            return value

        return value

    def _fill_checkbox(self, target: Locator, answer: str, field: DetectedField | None = None) -> None:
        yes = normalize_text(answer) in {
            "yes", "evet", "true", "1", "ja", "oui", "sim", "si", "checked"
        }
        try:
            checked = target.is_checked()
        except Exception:
            checked = target.get_attribute("aria-checked") == "true"
        if checked == yes:
            return
        try:
            target.click(force=True)
            return
        except Exception as click_error:
            # A checkbox the page never means the applicant to click.  Ashby
            # renders "Are you willing to work from the required location?" as
            # two aria-pressed buttons with a display:none checkbox holding the
            # value; force=True cannot help, because an element with no box has
            # no point to click.  The visible surrogate is the answer.
            if field is None or not self._toggle_surrogate_checkbox(field, yes):
                raise click_error

    def _toggle_surrogate_checkbox(self, field: DetectedField, want: bool) -> bool:
        """Drive a hidden checkbox through whatever the page shows instead.

        Three surrogates, in the order a person would find them: the control's
        own ``<label>``, a boolean button beside it (Ashby's
        ``aria-pressed`` / ``data-option`` pair), and finally the native
        ``checked`` setter with bubbled events, which is how a React form is
        reached when it offers nothing clickable at all.
        """
        try:
            result = self._scope.evaluate(
                r"""
                async ({key, want}) => {
                  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                  const norm = v => clean(v).toLowerCase()
                    .normalize('NFKD').replace(/[̀-ͯ]/g, '');
                  const YES = ['yes','evet','ja','oui','si','sim','true','on','tak','ano','da'];
                  const NO  = ['no','hayir','nein','nee','non','nao','false','off','nie','nej'];
                  const wantWords = want ? YES : NO;
                  // React 18 batches: the DOM does not carry the new state in
                  // the same tick as the click.  Checking synchronously made an
                  // Ashby button that HAD worked look like a failure.
                  const settle = () => new Promise(done => setTimeout(
                    () => requestAnimationFrame(() => done()), 70
                  ));
                  const node = document.querySelector(
                    `[data-eaa-field="${CSS.escape(key)}"]`
                  );
                  if (!node) return {ok:false, why:'no-node'};
                  const state = () => node.matches('input')
                    ? Boolean(node.checked)
                    : node.getAttribute('aria-checked') === 'true';

                  const clickable = el => {
                    if (!el) return false;
                    const r = el.getBoundingClientRect();
                    const s = getComputedStyle(el);
                    return r.width > 0 && r.height > 0
                      && s.display !== 'none' && s.visibility !== 'hidden';
                  };
                  const tryClick = el => {
                    if (!clickable(el)) return false;
                    el.click();
                    return true;
                  };

                  // 1. The control's own label.
                  const own = (node.id
                    ? document.querySelector(`label[for="${CSS.escape(node.id)}"]`)
                    : null) || node.closest('label');
                  if (tryClick(own)) {
                    await settle();
                    if (state() === want) return {ok:true, via:'label'};
                  }

                  // 2. A boolean button in the same wrapper.  Only an exact
                  //    boolean word counts: a stray "Save" button beside a
                  //    consent box must never be pressed on the applicant's
                  //    behalf.
                  const wrap = node.parentElement;
                  const buttons = wrap ? [...wrap.querySelectorAll(
                    'button,[role="button"],[role="switch"],[role="radio"],[data-option]'
                  )] : [];
                  const booleanWord = el => [
                    el.getAttribute('data-option'),
                    el.getAttribute('aria-label'),
                    el.value,
                    el.innerText
                  ].map(norm).filter(Boolean);
                  const match = buttons.find(
                    el => booleanWord(el).some(w => wantWords.includes(w))
                  );
                  if (tryClick(match)) {
                    await settle();
                    const pressed = match.getAttribute('aria-pressed') === 'true'
                      || match.getAttribute('aria-checked') === 'true';
                    if (state() === want || pressed) {
                      return {ok:true, via:'button', text:clean(match.innerText)};
                    }
                    // The page HAS a visible answer for this question and it
                    // did not take.  Forcing the hidden input now would report
                    // an answer the form never received.
                    return {ok:false, why:'button-refused'};
                  }
                  if (buttons.some(el => booleanWord(el).some(
                    w => YES.includes(w) || NO.includes(w)
                  ))) {
                    return {ok:false, why:'no-button-for-answer'};
                  }

                  // 3. Nothing visible to press at all.  Set the value the way
                  //    React listens for it.
                  if (node.matches('input')) {
                    const setter = Object.getOwnPropertyDescriptor(
                      HTMLInputElement.prototype, 'checked'
                    )?.set;
                    setter?.call(node, want);
                    node.dispatchEvent(new Event('input', {bubbles:true}));
                    node.dispatchEvent(new Event('change', {bubbles:true}));
                    await settle();
                    if (state() === want) return {ok:true, via:'setter'};
                  }
                  return {ok:false, why:'no-surrogate'};
                }
                """,
                {"key": field.key, "want": bool(want)},
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_toggle_surrogate_checkbox")
            return False
        if not isinstance(result, dict) or not result.get("ok"):
            obs.event(
                "checkbox.surrogate_missing",
                field=str(field.key or ""),
                label=str(field.label or "")[:120],
                why=str((result or {}).get("why", "")),
                level="WARNING",
            )
            return False
        via = str(result.get("via", ""))
        print(
            f"      [CHECKBOX-SURROGATE] {str(field.label)[:40]}: gizli kutu "
            f"{via} ile ayarlandi -> {'Yes' if want else 'No'}"
        )
        obs.event(
            "checkbox.surrogate_used",
            field=str(field.key or ""),
            label=str(field.label or "")[:120],
            via=via,
            want=bool(want),
        )
        return True

    def _fill_radio(self, field: DetectedField, answer: str) -> None:
        choice = find_option(answer, field.options)
        if choice is None:
            raise RuntimeError(
                f"Radio eşleşmedi: {answer}; seçenekler={field.options}"
            )
        result = self._scope.evaluate(
            r"""
            ({key, wanted}) => {
              const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
              const norm = value => clean(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
              const boolValue = value => {
                const x = norm(value);
                if (['yes','evet','ja','oui','si','sim','true','1','ano','tak'].includes(x)) return 'yes';
                if (['no','hayir','nee','nein','non','nao','false','0','nie','nej'].includes(x)) return 'no';
                return '';
              };
              const controls = [...document.querySelectorAll(
                `[data-eaa-radio-group="${CSS.escape(key)}"],[data-eaa-choice-group="${CSS.escape(key)}"]`
              )];
              const optionText = control => {
                if (control.id) {
                  const label = document.querySelector(`label[for="${CSS.escape(control.id)}"]`);
                  if (label) return clean(label.innerText);
                }
                return clean(control.getAttribute('aria-label') || control.closest('label')?.innerText || control.value || control.innerText);
              };
              const wantedNorm = norm(wanted);
              const wantedBool = boolValue(wanted);
              const chosen = controls.find(control => {
                const text = optionText(control);
                return norm(text) === wantedNorm || (wantedBool && boolValue(text) === wantedBool);
              });
              if (!chosen) return {ok:false, options:controls.map(optionText)};
              const customChoice = chosen.hasAttribute('data-eaa-choice-group');
              const clickable = (chosen.id ? document.querySelector(`label[for="${CSS.escape(chosen.id)}"]`) : null)
                || chosen.closest('label') || chosen;
              clickable.click();
              if (chosen.matches('input[type="radio"]') && !chosen.checked) {
                const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked')?.set;
                setter?.call(chosen, true);
                chosen.dispatchEvent(new Event('input', {bubbles:true}));
                chosen.dispatchEvent(new Event('change', {bubbles:true}));
              }
              if (chosen.getAttribute('role') === 'radio' && chosen.getAttribute('aria-checked') !== 'true') {
                chosen.setAttribute('aria-checked', 'true');
                chosen.dispatchEvent(new Event('change', {bubbles:true}));
              }
              const semanticState = ['true','checked','selected','on','active'];
              const state = value => semanticState.includes(norm(value));
              const classState = [...(chosen.classList || [])].some(token =>
                token === 'active' || /(^|[-_])(selected|checked|chosen|pressed)([-_]|$)/i.test(token)
              );
              const checked = chosen.matches('input')
                ? Boolean(chosen.checked)
                : state(chosen.getAttribute('aria-checked'))
                  || state(chosen.getAttribute('aria-pressed'))
                  || state(chosen.getAttribute('data-selected'))
                  || state(chosen.getAttribute('data-checked'))
                  || state(chosen.getAttribute('data-state'))
                  || classState;
              // Custom button libraries do not always expose state in the same
              // event turn. The outer ordered verifier re-extracts live DOM;
              // reaching this point proves the bounded, exact option was
              // clicked and permits that verification pass to run.
              return {ok:checked || customChoice, selected:optionText(chosen), options:controls.map(optionText)};
            }
            """,
            {"key": field.key, "wanted": choice},
        )
        if not result.get("ok"):
            raise RuntimeError(
                f"Radio seçilemedi: {answer}; seçenekler={result.get('options', [])}"
            )

    def _fill_checkbox_group(self, field: DetectedField, answer: str) -> None:
        requested = [part.strip() for part in answer.split("||") if part.strip()]
        matched: list[str] = []
        for part in requested:
            choice = find_option(part, field.options)
            if choice and choice not in matched:
                matched.append(choice)
        if not matched:
            raise RuntimeError(
                f"Checkbox grubu eşleşmedi: {answer}; seçenekler={field.options}"
            )
        result = self._scope.evaluate(
            r"""
            ({key, wanted}) => {
              const clean = value => String(value || '').replace(/\s+/g, ' ').trim();
              const norm = value => clean(value).toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '');
              const wantedSet = new Set(wanted.map(norm));
              const stamped = [...document.querySelectorAll(`[data-eaa-checkbox-group="${CSS.escape(key)}"]`)];
              const optionText = control => {
                if (control.id) {
                  const label = document.querySelector(`label[for="${CSS.escape(control.id)}"]`);
                  if (label) return clean(label.innerText);
                }
                return clean(control.getAttribute('aria-label') || control.closest('label')?.innerText || control.value || control.innerText);
              };
              // ONE OPTION IS ONE ANSWER, NOT ONE NODE.
              //
              // Jobvite draws each checkbox twice: the real <input> and an <i>
              // that carries the tick and its own aria-checked. Both got the
              // group stamp, so a two-option Yes/No question arrived here as
              // four controls -- the loop below toggled the same answer twice
              // (the <i> click flips the <input>, which the next pass then
              // reads as already done or undoes), and the verifier counted one
              // checked "No" as two and rejected a form that was correct.
              // Collapse to one control per option text, preferring the real
              // input, which is the node that actually holds the state.
              const byOption = new Map();
              for (const control of stamped) {
                const optionKey = norm(optionText(control));
                if (!byOption.has(optionKey) || control.matches('input')) {
                  byOption.set(optionKey, control);
                }
              }
              const controls = [...byOption.values()];
              for (const control of controls) {
                const want = wantedSet.has(norm(optionText(control)));
                const checked = control.matches('input') ? Boolean(control.checked) : control.getAttribute('aria-checked') === 'true';
                if (checked !== want) {
                  const clickable = (control.id ? document.querySelector(`label[for="${CSS.escape(control.id)}"]`) : null)
                    || control.closest('label') || control;
                  clickable.click();
                  const after = control.matches('input') ? Boolean(control.checked) : control.getAttribute('aria-checked') === 'true';
                  if (after !== want && control.matches('input')) {
                    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'checked')?.set;
                    setter?.call(control, want);
                    control.dispatchEvent(new Event('input', {bubbles:true}));
                    control.dispatchEvent(new Event('change', {bubbles:true}));
                  }
                }
              }
              const selected = controls.filter(control => control.matches('input') ? control.checked : control.getAttribute('aria-checked') === 'true').map(optionText);
              return {ok:selected.length === wantedSet.size && selected.every(item => wantedSet.has(norm(item))), selected};
            }
            """,
            {"key": field.key, "wanted": matched},
        )
        if not result.get("ok"):
            raise RuntimeError(
                f"Checkbox grubu doğrulanamadı: beklenen={matched}, seçilen={result.get('selected', [])}"
            )

    @staticmethod
    def _dropdown_aliases(answer: str) -> list[str]:
        return semantic_search_terms(answer)

    def _visible_dropdown_option_texts(self) -> list[str]:
        try:
            values = self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && st.display!=='none' && st.visibility!=='hidden';
                  };
                  const matched=[...document.querySelectorAll(
                    '[role="option"],[role="menuitem"],[role="listbox"] li,'
                    +'[data-automation-id*="option"],[data-value],'
                    +'[class*="option" i],[class*="dropdown" i] li,'
                    +'[class*="menu" i] li,'
                    // Lever renders each city as <div class="dropdown-location">
                    // inside <div class="dropdown-results">; no li, no role,
                    // so every selector above missed the entire list.
                    +'[class*="dropdown-results" i] > *,[class*="dropdown-item" i],'
                    +'[class*="dropdown-location" i],[class*="suggestion" i] li,'
                    +'[class*="typeahead" i] li,[class*="autocomplete" i] li'
                  )].filter(visible).slice(0,400);
                  // Innermost matches only: a wrapper that contains another
                  // candidate is the list, and its innerText is every row
                  // glued into one unmatchable blob.
                  const nodes=matched.filter(
                    el=>!matched.some(other=>other!==el && el.contains(other))
                  );
                  const out=[];
                  for(const node of nodes){
                    const text=clean(
                      (node.innerText||node.textContent||'')+' '
                      +(node.getAttribute('aria-label')||'')
                    );
                    if(text && !out.includes(text)) out.push(text);
                    if(out.length>=120) break;
                  }
                  return out;
                }
                """
            ) or []
            return [str(x) for x in values if str(x).strip()]
        except Exception:
            return []

    def _click_visible_dropdown_choice(
        self,
        target: Locator,
        answer: str,
        aliases: list[str],
    ) -> bool:
        visible = self._visible_dropdown_option_texts()
        if not visible:
            return False

        choice = find_option(answer, visible, threshold=0.68)
        if choice is None:
            for alias in aliases:
                choice = find_option(alias, visible, threshold=0.68)
                if choice is not None:
                    break
        if choice is None:
            return False

        try:
            return bool(target.evaluate(
                r"""
                (control, wanted) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && st.display!=='none' && st.visibility!=='hidden';
                  };
                  const controlsId=control.getAttribute?.('aria-controls')||control.getAttribute?.('aria-owns')||'';
                  const owned=controlsId ? document.getElementById(controlsId) : null;
                  const containers=[...document.querySelectorAll(
                    '[role="listbox"],[role="menu"],[data-radix-popper-content-wrapper],'
                    +'[class*="popover" i],[class*="dropdown" i],[class*="select-menu" i],'
                    +'[class*="menu-list" i],[class*="autocomplete" i]'
                  )].filter(visible);
                  const cr=control.getBoundingClientRect();
                  containers.sort((a,b)=>{
                    const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                    const ad=Math.abs(ar.top-cr.bottom)+Math.abs(ar.left-cr.left);
                    const bd=Math.abs(br.top-cr.bottom)+Math.abs(br.left-cr.left);
                    return ad-bd;
                  });
                  const roots=owned&&visible(owned) ? [owned] : containers.slice(0,3);
                  const selectors='[role="option"],[role="menuitem"],[role="listbox"] li,'
                    +'[data-automation-id*="option"],[data-value],'
                    +'[class*="option" i],[class*="dropdown" i] li,[class*="menu" i] li,'
                    +'[class*="dropdown-results" i] > *,[class*="dropdown-item" i],'
                    +'[class*="dropdown-location" i],[class*="suggestion" i] li,'
                    +'[class*="typeahead" i] li,[class*="autocomplete" i] li';
                  const matched=[...(roots.length ? roots : [document])]
                    .flatMap(root=>[...root.querySelectorAll(selectors)])
                    .filter(visible).slice(0,400);
                  const nodes=matched.filter(
                    el=>!matched.some(other=>other!==el && el.contains(other))
                  );
                  const w=norm(wanted);
                  const scored=nodes.map(el=>{
                    const t=norm(
                      (el.innerText||el.textContent||'')+' '
                      +(el.getAttribute('aria-label')||'')
                    );
                    let score=0;
                    if(t===w) score=100;
                    else if(t.startsWith(w+' ')||t.endsWith(' '+w)) score=90;
                    else if(t.includes(w)||w.includes(t)) score=75;
                    return {el,score};
                  }).filter(x=>x.score>0).sort((a,b)=>b.score-a.score);
                  if(!scored.length) return false;
                  const picked=scored[0].el;
                  // One option must receive one click.  The old path dispatched
                  // a synthetic click and then called picked.click() again,
                  // toggling some widgets twice or appending duplicate chips.
                  control.removeAttribute('data-eaa-selection-receipt');
                  control.setAttribute(
                    'data-eaa-option-click-receipt',
                    clean(picked.innerText||picked.textContent||picked.getAttribute('aria-label')||wanted)
                  );
                  try{
                    picked.click();
                  }catch(_){
                    try{picked.dispatchEvent(new MouseEvent('click',{bubbles:true,cancelable:true,view:window}));}
                    catch(__){ return false; }
                  }
                  return true;
                }
                """,
                choice,
            ))
        except Exception:
            return False

    def _dropdown_choice_committed(self, target: Locator, expected: str) -> bool:
        """Verify framework state, not merely that an option received a click."""
        try:
            return bool(target.evaluate(
                r"""
                (node, wanted) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const w=norm(wanted);
                  const clicked=clean(node.getAttribute?.('data-eaa-option-click-receipt')||'');
                  const wantedValues=[w,norm(clicked)].filter(Boolean);
                  const matches=v=>wantedValues.some(candidate=>
                    v===candidate || (candidate.length>=4 && (v.includes(candidate)||candidate.includes(v)))
                  );
                  const accept=value=>{
                    node.setAttribute('data-eaa-selection-receipt', clean(value||clicked||wanted));
                    node.removeAttribute('data-eaa-option-click-receipt');
                    return true;
                  };
                  const role=norm(node.getAttribute?.('role'));
                  const autocomplete=Boolean(node.getAttribute?.('aria-autocomplete'))
                    || role==='combobox' || Boolean(node.getAttribute?.('aria-haspopup'));
                  // A hidden companion named "selected*" IS the widget's
                  // receipt. Lever keeps input#selected-location empty until a
                  // suggestion row is clicked, while the visible box happily
                  // shows whatever was typed -- so the visible value alone
                  // once "confirmed" a city that was never selected.
                  const pending=(()=>{
                    // Only THIS control's companion counts: it must name the
                    // same thing (selectedLocation next to location), so an
                    // unrelated hidden field elsewhere in the form cannot veto
                    // a good selection.
                    const own=norm(
                      (node.getAttribute?.('name')||'')+' '+(node.getAttribute?.('id')||'')
                    ).split(/[^a-z0-9]+/).filter(t=>t.length>=4);
                    if(!own.length) return false;
                    let parent=node;
                    for(let i=0;i<3&&parent;i++,parent=parent.parentElement){
                      for(const hidden of parent.querySelectorAll?.('input[type="hidden"]')||[]){
                        const id=norm(
                          (hidden.getAttribute('name')||'')+' '+(hidden.getAttribute('id')||'')
                        );
                        if(id.includes('selected') && own.some(t=>id.includes(t))
                          && !clean(hidden.value)) return true;
                      }
                    }
                    return false;
                  })();
                  if(pending) return false;
                  const values=[
                    autocomplete ? '' : node.value,node.getAttribute?.('aria-valuetext'),
                    node.getAttribute?.('data-value'),node.getAttribute?.('data-selected-value')
                  ].map(norm).filter(Boolean);
                  if(values.some(matches)) return accept(clicked||wanted);
                  const controlsId=node.getAttribute?.('aria-controls')||node.getAttribute?.('aria-owns')||'';
                  const owned=controlsId ? document.getElementById(controlsId) : null;
                  const selected=owned?.querySelector?.('[aria-selected="true"],[data-state="checked"],[data-selected="true"]');
                  const selectedRaw=clean(selected?.innerText||selected?.textContent||selected?.getAttribute?.('aria-label'));
                  const selectedText=norm(selectedRaw);
                  if(selectedText && matches(selectedText)) return accept(selectedRaw);
                  // Search inputs can display arbitrary typed text before a
                  // real selection exists. Accept their value only after the
                  // owned popup has closed/collapsed following the click.
                  const expanded=node.getAttribute?.('aria-expanded');
                  const ownedVisible=owned && (()=>{
                    const r=owned.getBoundingClientRect(), s=getComputedStyle(owned);
                    return r.width>2 && r.height>2 && s.display!=='none' && s.visibility!=='hidden';
                  })();
                  const inputValue=norm(node.value);
                  if(clicked && autocomplete && inputValue
                    && (expanded==='false' || (expanded!== 'true' && !ownedVisible))
                    && matches(inputValue)) return accept(clicked);
                  let parent=node;
                  for(let i=0;i<4&&parent;i++,parent=parent.parentElement){
                    const local=parent.querySelector?.(
                      '[aria-selected="true"],[data-state="checked"],[data-selected="true"],'
                      +'[class*="singleValue" i],[class*="selected-value" i]'
                    );
                    const raw=clean(local?.innerText||local?.textContent||local?.getAttribute?.('aria-label'));
                    const text=norm(raw);
                    if(text && matches(text)) return accept(raw);
                    // A MULTISELECT keeps its receipt as a chip beside the
                    // input, not as a value on it: Workday empties the box
                    // once the row is picked and shows "Microsoft 365" as a
                    // removable pill. Without this the commit reads as
                    // "0 items selected" and a real selection is discarded.
                    for(const chip of parent.querySelectorAll?.(
                      '[data-automation-id*="selectedItem" i],[data-automation-id*="pill" i],'
                      +'[class*="chip" i],[class*="pill" i],[class*="tag" i],'
                      +'[class*="token" i],[role="listitem"]'
                    )||[]){
                      const chipRaw=clean(chip.innerText||chip.textContent||chip.getAttribute?.('aria-label'));
                      if(chipRaw && matches(norm(chipRaw))) return accept(chipRaw);
                    }
                  }
                  return false;
                }
                """,
                expected,
            ))
        except Exception:
            return False

    def _nearest_dropdown_search_input(self, target: Locator) -> Locator | None:
        try:
            target.evaluate(
                r"""
                node => {
                  document.querySelectorAll('[data-eaa-dropdown-search]').forEach(
                    el=>el.removeAttribute('data-eaa-dropdown-search')
                  );
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && st.display!=='none' && st.visibility!=='hidden';
                  };
                  const nr=node.getBoundingClientRect();
                  const candidates=[...document.querySelectorAll(
                    'input[placeholder*="search" i],input[placeholder*="country" i],'
                    +'input[aria-label*="search" i],input[aria-label*="country" i],'
                    +'input[role="searchbox"]'
                  )].filter(el=>visible(el)&&el!==node);
                  candidates.sort((a,b)=>{
                    const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                    const ad=Math.abs(ar.top-nr.top)+Math.abs(ar.left-nr.left);
                    const bd=Math.abs(br.top-nr.top)+Math.abs(br.left-nr.left);
                    return ad-bd;
                  });
                  if(candidates[0]) candidates[0].setAttribute('data-eaa-dropdown-search','1');
                }
                """
            )
            loc = self._scope.locator('[data-eaa-dropdown-search="1"]').first
            return loc if loc.count() else None
        except Exception:
            return None

    @staticmethod
    def _input_candidate_for_type(term: str, input_type: str) -> str:
        text = str(term or "").strip()
        kind = str(input_type or "").casefold()
        if kind in {"number", "range"}:
            numeric = re.sub(r"[^0-9.,-]", "", text)
            return numeric or text.lstrip("+")
        return text

    #: Süpürme sınırları. Uzun ülke listeleri ~250 satır; 0.12'lik adım
    #: yaklaşık 8-9 ekran demek ve tipik bir listeyi tamamen kapsıyor.
    SWEEP_STEP_RATIO = 0.12
    SWEEP_MAX_STEPS = 12
    SWEEP_BUDGET_MS = 3500

    def _sweep_dropdown_options(
        self, target: Locator, answer: str, terms: list[str]
    ) -> bool:
        """Açık listeyi baştan sona küçük adımlarla tarayarak seçeneği bul.

        Oran tahmini yalnızca alfabetik listelerde işe yarar. Bu süpürme
        sıralamadan bağımsızdır: her adımda GÖRÜNÜR seçeneklere bakar, yani
        sanal listede o an render edilmiş olanları değerlendirir.

        Bütçelidir: adım sayısı ve toplam süre sınırlı, böylece çözülemeyen
        bir widget işi kilitlemez.
        """
        import time as _time

        deadline = _time.monotonic() + (self.SWEEP_BUDGET_MS / 1000.0)
        seen_signatures: set[str] = set()
        position = 0.0

        for _ in range(self.SWEEP_MAX_STEPS):
            self._check_cancelled()
            if _time.monotonic() > deadline:
                break
            try:
                state = self._scope.evaluate(
                    r"""
                    ratio => {
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>0 && r.height>0
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const boxes=[...document.querySelectorAll(
                        '[role="listbox"],[role="menu"],'
                        +'[class*="dropdown" i],[class*="menu" i],'
                        +'[class*="virtual" i],[class*="scroll" i]'
                      )].filter(el=>visible(el)&&el.scrollHeight>el.clientHeight+24);
                      boxes.sort((a,b)=>{
                        const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                        return (ar.width*ar.height)-(br.width*br.height);
                      });
                      const box=boxes[0];
                      if(!box) return null;
                      const max=Math.max(0,box.scrollHeight-box.clientHeight);
                      if(max<=0) return null;
                      box.scrollTop=Math.round(max*ratio);
                      box.dispatchEvent(new Event('scroll',{bubbles:true}));
                      const items=[...box.querySelectorAll(
                        '[role="option"],li,[class*="option" i],[class*="item" i]'
                      )].filter(visible).slice(0,60);
                      return {
                        atEnd: box.scrollTop >= max - 2,
                        signature: items.map(el=>(el.innerText||'').trim()).join('|').slice(0,400)
                      };
                    }
                    """,
                    round(position, 3),
                )
            except Exception:
                return False
            if not state:
                return False

            signature = str(state.get("signature") or "")
            # Aynı içerik iki kez görüldüyse liste ilerlemiyor demektir.
            if signature and signature in seen_signatures:
                if bool(state.get("atEnd")):
                    break
                position = min(1.0, position + self.SWEEP_STEP_RATIO)
                continue
            if signature:
                seen_signatures.add(signature)

            self.page.wait_for_timeout(55)
            if self._click_visible_dropdown_choice(target, answer, terms):
                self.page.wait_for_timeout(70)
                if self._dropdown_choice_committed(target, answer):
                    print(f"      ~ dropdown süpürme ile bulundu: {answer[:60]}")
                    return True

            if bool(state.get("atEnd")):
                break
            position = min(1.0, position + self.SWEEP_STEP_RATIO)
        return False

    def _select_virtualized_dropdown(
        self,
        target: Locator,
        *,
        answer: str,
        known_options: list[str] | None = None,
        phone_dial: bool = False,
    ) -> bool:
        """General option-resolution pipeline for native-like custom controls.

        Strategy order is deliberate and cheap-first:
        visible semantic match -> editable value/typeahead -> popup search box ->
        keyboard typeahead -> direct virtual-list jump -> final editable fallback.
        Every strategy uses the same semantic aliases, so Country/Gender/Level/
        Yes-No/Source/Region/Phone-code all benefit from the same executor.
        """
        aliases = semantic_search_terms(answer)
        if phone_dial:
            # The user's observed widgets often reveal Turkey immediately when
            # typing just 90. Do this BEFORE any scrolling.
            aliases = ["90", "+90", "Turkey", "Türkiye", "Turkiye", *aliases]
        exact_choice = find_option(answer, list(known_options or []))
        if exact_choice:
            aliases = [exact_choice, *aliases]
        # Stable unique order.
        terms: list[str] = []
        for item in aliases:
            if item and item not in terms:
                terms.append(item)
        terms = terms[:12]

        try:
            target.click(force=True, timeout=1200)
        except Exception:
            try:
                target.press("Space")
            except Exception:
                return False
        self.page.wait_for_timeout(55)

        # 0) It may already be visible after opening; resolve semantically using
        # Python's find_option (localized bool/gender/level/country aware).
        if self._click_visible_dropdown_choice(target, answer, terms):
            self.page.wait_for_timeout(70)
            if self._dropdown_choice_committed(target, answer):
                return True

        # 1) If the extracted control itself is editable, TYPE/FILL FIRST. This
        # fixes numeric Code comboboxes and autocomplete fields without scrolling.
        try:
            state = target.evaluate(
                r"""
                node => ({
                  tag:String(node.tagName||'').toLowerCase(),
                  type:String(node.type||'').toLowerCase(),
                  role:String(node.getAttribute?.('role')||'').toLowerCase(),
                  readOnly:Boolean(node.readOnly)||node.getAttribute?.('aria-readonly')==='true',
                  disabled:Boolean(node.disabled)||node.getAttribute?.('aria-disabled')==='true',
                  contentEditable:Boolean(node.isContentEditable),
                  value:String(node.value||'')
                })
                """
            ) or {}
        except Exception:
            state = {}
        editable = (
            not state.get("readOnly")
            and not state.get("disabled")
            and (state.get("tag") in {"input", "textarea"} or state.get("contentEditable"))
        )
        if editable:
            for term in terms[:8]:
                self._check_cancelled()
                candidate = self._input_candidate_for_type(term, str(state.get("type") or ""))
                if not candidate:
                    continue
                try:
                    target.fill(candidate, timeout=650)
                    self.page.wait_for_timeout(55)
                except Exception:
                    try:
                        target.press("Control+A")
                        target.type(candidate, delay=0, timeout=650)
                        self.page.wait_for_timeout(55)
                    except Exception:
                        continue

                if self._click_visible_dropdown_choice(target, answer, terms):
                    self.page.wait_for_timeout(70)
                    if self._dropdown_choice_committed(target, answer):
                        return True

                # Plain numeric/code input: the typed value itself can be the
                # accepted answer. Verification after this method is authoritative.
                if str(state.get("type") or "") in {"number", "tel"}:
                    try:
                        target.press("Tab")
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "_select_virtualized_dropdown")
                    return True

        # 2) Searchable popup: type candidate terms into its NEAREST search box.
        search = self._nearest_dropdown_search_input(target)
        if search is not None:
            for term in terms[:8]:
                self._check_cancelled()
                try:
                    search.fill(term, timeout=650)
                    self.page.wait_for_timeout(55)
                except Exception:
                    continue
                if self._click_visible_dropdown_choice(target, answer, terms):
                    self.page.wait_for_timeout(70)
                    if self._dropdown_choice_committed(target, answer):
                        return True

        # 3) Keyboard typeahead on non-editable controls. Re-open/reset between
        # terms so strings never concatenate into nonsense.
        for term in terms[:6]:
            self._check_cancelled()
            try:
                target.click(force=True, timeout=700)
                self.page.keyboard.type(term, delay=0)
                self.page.wait_for_timeout(55)
            except Exception:
                continue
            if self._click_visible_dropdown_choice(target, answer, terms):
                self.page.wait_for_timeout(70)
                if self._dropdown_choice_committed(target, answer):
                    return True
            try:
                self.page.keyboard.press("Escape")
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_select_virtualized_dropdown")

        # 4b) SIRALI TARAMA (V97).
        #
        # Aşağıdaki oran tabanlı sıçrama alfabetik sıralı listelerde iyi
        # çalışıyor, ama yalnızca ~5 nokta örnekliyor ve listenin alfabetik
        # olduğunu varsayıyor. "How did you hear about us?", deneyim seviyesi,
        # departman gibi KEYFİ SIRALI listelerde tahmin işe yaramıyor ve
        # aradaki seçenekler hiç görülmüyor — kullanıcının "kaydırmalıysa
        # seçenekleri görememe" dediği durum tam olarak bu.
        #
        # Bu yüzden önce ucuz, deterministik bir süpürme: listeyi küçük
        # adımlarla baştan sona kaydır ve her adımda görünür seçenekleri dene.
        # Sınırlı (adım + süre) olduğu için maliyeti öngörülebilir.
        if self._sweep_dropdown_options(target, answer, terms):
            return True

        # 4) Virtualized list fallback. Estimate alphabetic position for ANY text
        # value; known option indexes are even more precise. Scroll only the open
        # list container, never the application page.
        ratios: list[float] = []
        opts = list(known_options or [])
        if opts and exact_choice:
            for i, opt in enumerate(opts):
                if normalize_text(opt) == normalize_text(exact_choice):
                    ratios.append(i / max(1, len(opts) - 1))
                    break
        for term in terms:
            normalized = normalize_text(term)
            alpha = next((ch for ch in normalized if 'a' <= ch <= 'z'), '')
            if alpha:
                base = (ord(alpha) - ord('a')) / 25
                ratios.extend([base, max(0, base - .08), min(1, base + .08)])
                break
        ratios.extend([0.0, 0.25, 0.5, 0.75, 1.0])

        seen: set[float] = set()
        for ratio in ratios[:10]:
            ratio = round(max(0.0, min(1.0, float(ratio))), 3)
            if ratio in seen:
                continue
            seen.add(ratio)
            self._check_cancelled()
            try:
                scrolled = bool(self._scope.evaluate(
                    r"""
                    ratio => {
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        return r.width>0 && r.height>0
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const boxes=[...document.querySelectorAll(
                        '[role="listbox"],[role="menu"],'
                        +'[class*="dropdown" i],[class*="menu" i],'
                        +'[class*="virtual" i],[class*="scroll" i]'
                      )].filter(el=>visible(el)&&el.scrollHeight>el.clientHeight+24);
                      boxes.sort((a,b)=>{
                        const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                        return (ar.width*ar.height)-(br.width*br.height);
                      });
                      const box=boxes[0];
                      if(!box) return false;
                      const max=Math.max(0,box.scrollHeight-box.clientHeight);
                      box.scrollTop=Math.round(max*ratio);
                      box.dispatchEvent(new Event('scroll',{bubbles:true}));
                      return true;
                    }
                    """,
                    ratio,
                ))
            except Exception:
                scrolled = False
            if not scrolled:
                continue
            self.page.wait_for_timeout(70)
            if self._click_visible_dropdown_choice(target, answer, terms):
                self.page.wait_for_timeout(70)
                if self._dropdown_choice_committed(target, answer):
                    return True

        try:
            self.page.keyboard.press("Escape")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_select_virtualized_dropdown")
        return False

    def _fill_combobox(self, target: Locator, field: DetectedField, answer: str) -> None:
        if self._is_phone_dial_field_runtime(field):
            self._select_virtualized_dropdown(
                target,
                answer="Turkey +90",
                known_options=field.options,
                phone_dial=True,
            )
            if self._any_verified_turkey_phone_country():
                self._phone_country_ready = True
                return
            # Secondary structural path for widgets whose click target is a
            # sibling/flag button rather than the extracted combobox itself.
            self._ensure_phone_country_selector()
            if self._any_verified_turkey_phone_country():
                self._phone_country_ready = True
                return
            self._phone_country_ready = False
            raise RuntimeError("Phone dial selector could not be verified as Türkiye +90")

        if self._single_choice_field(field):
            state = self._prepare_single_choice_control(target, answer)
            if state == "already_exact":
                return
            if state == "cleared":
                self.page.wait_for_timeout(70)

        # A NATIVE <select> WITH NOTHING IN IT CANNOT BE TYPED INTO.
        #
        # SuccessFactors builds "Province / State" from the country, so before
        # that resolves the element is a real <select> holding only its
        # placeholder. The pipeline below falls through to its typeahead and
        # editable-value strategies, and on the live form the box ended up
        # reading "undefinedIstanbul" -- a value no option ever offered,
        # sitting in a required field of a real employer's application.
        #
        # This is NOT the "a combobox reports no options until it is opened"
        # case that `_discover_live_options` exists for: those are inputs and
        # buttons, and a Workday prompt is answered by typing. A native select
        # is the one control where typing can never produce a choice, so an
        # empty one is a dependency that has not resolved yet. Say that,
        # instead of writing something into it.
        try:
            empty_select = bool(target.evaluate(_EMPTY_SELECT_JS))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_dependent_select_probe")
            empty_select = False
        if empty_select:
            obs.event(
                "field.select_has_no_options", level="WARNING",
                label=str(field.label or "")[:120], answer=str(answer)[:60],
            )
            raise RuntimeError(
                f"Bu liste henüz boş, başka bir alana bağlı: {field.label}"
            )

        choice = find_option(answer, field.options) if field.options else None
        if self._select_virtualized_dropdown(
            target,
            answer=choice or answer,
            known_options=field.options,
            phone_dial=False,
        ):
            return
        intent = classify_intent(field.label, field.context_text, kind=field.kind, options=list(field.options or []))
        if intent in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
            if self._select_virtualized_dropdown(
                target, answer="Other", known_options=field.options, phone_dial=False
            ):
                print(f"      [FORM-AGENT] country not listed -> selected Other for {field.label[:90]}")
                return
        raise RuntimeError(
            f"Dropdown eşleşmedi/seçilemedi: {answer}; "
            f"seçenekler={list(field.options or [])[:12]}"
            + (
                f" ... (+{len(field.options)-12})"
                if len(field.options or []) > 12 else ""
            )
        )

    def _prepare_single_choice_control(self, target: Locator, answer: str) -> str:
        """Deduplicate tag/chip comboboxes before choosing one exact option.

        Some recruitment forms implement a logically single Source/Location
        question with a reusable multi-value component. Re-selecting appends a
        second chip; wrapper text then made old verifiers believe every answer
        succeeded. Remove only explicit chip delete controls inside the nearest
        widget root. Never click arbitrary surrounding buttons.
        """
        try:
            result = target.evaluate(
                r"""
                (node, wanted) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const w=norm(wanted);
                  const text=el=>{
                    const clone=el.cloneNode(true);
                    clone.querySelectorAll('button,svg,[aria-label*="remove" i],[aria-label*="delete" i]').forEach(x=>x.remove());
                    return clean(clone.innerText||clone.textContent||el.getAttribute?.('aria-label')||'');
                  };
                  let owner=node;
                  let chips=[];
                  for(let depth=0;owner&&depth<5;depth++,owner=owner.parentElement){
                    chips=[...owner.querySelectorAll(
                      '[class*="multi-value" i],[class*="multiValue" i],'
                      +'[data-testid*="multi-value" i],[class*="chip" i],'
                      +'[class*="tag" i]'
                    )].filter(el=>el.querySelector(
                      'button,[role="button"],[aria-label*="remove" i],[aria-label*="delete" i]'
                    ));
                    if(chips.length) break;
                  }
                  const values=chips.map(text).filter(Boolean);
                  if(values.length===1){
                    const v=norm(values[0]);
                    if(v===w || (w.length>=4 && (v.includes(w)||w.includes(v)))){
                      return {state:'already_exact',values};
                    }
                  }
                  node.removeAttribute('data-eaa-selection-receipt');
                  node.removeAttribute('data-eaa-option-click-receipt');
                  let removed=0;
                  for(const chip of chips){
                    const remove=chip.querySelector(
                      '[aria-label*="remove" i],[aria-label*="delete" i],button,[role="button"]'
                    );
                    if(remove){ remove.click(); removed++; }
                  }
                  if(removed && node.matches?.('input,textarea')){
                    const setter=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value')?.set;
                    try{ setter?.call(node,''); }catch(_){ node.value=''; }
                    node.dispatchEvent(new Event('input',{bubbles:true}));
                    node.dispatchEvent(new Event('change',{bubbles:true}));
                  }
                  return {state:removed?'cleared':'empty',values,removed};
                }
                """,
                str(answer),
            ) or {}
            return str(result.get("state") or "empty")
        except Exception:
            return "unknown"


    #: Documents a whole application STEP can be dedicated to, in the
    #: languages the supported boards ship. Ordered so that a compound phrase
    #: is tested before the bare word it contains.
    DOCUMENT_SLOT_TOKENS: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("cover", (
            "cover letter", "coverletter", "cover-letter",
            "motivation letter", "motivationletter", "motivation statement",
            "anschreiben", "motivationsschreiben", "lettre de motivation",
            "lettera di presentazione", "carta de presentacion",
            "carta de motivacion", "motivatiebrief", "list motywacyjny",
            "personligt brev", "motivationsbrev", "on yazi", "niyet mektubu",
        )),
        ("photo", (
            "profile photo", "profile picture", "profilephoto", "headshot",
            "passport photo", "candidate photo", "profilfoto", "photo", "foto",
        )),
        ("resume", (
            "curriculum vitae", "lebenslauf", "ozgecmis", "resume", "cv",
        )),
    )

    _PAGE_HEADING_JS = r"""
    () => {
      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
      const visible=el=>{
        if(!el) return false;
        const s=getComputedStyle(el), r=el.getBoundingClientRect();
        return s.display!=='none' && s.visibility!=='hidden'
          && r.width>0 && r.height>0;
      };
      const nodes=[...document.querySelectorAll(
        'h1,h2,[role="heading"][aria-level="1"]'
      )];
      for(const el of nodes){
        if(!visible(el)) continue;
        const text=clean(el.innerText||el.textContent||'');
        if(text && text.length<=160) return text;
      }
      return '';
    }
    """

    @classmethod
    def _document_slots_in(cls, text: str) -> set[str]:
        """Every document type a piece of text names."""
        blob = normalize_text(text)
        if not blob:
            return set()
        found: set[str] = set()
        for slot, tokens in cls.DOCUMENT_SLOT_TOKENS:
            for token in tokens:
                if " " in token:
                    hit = token in blob
                else:
                    # "cv" must not match "cvent"; "photo" must not match
                    # "photos of the team".
                    hit = re.search(rf"(?:^|\s){re.escape(token)}(?:$|\s)", blob) is not None
                if hit:
                    found.add(slot)
                    break
        return found

    @classmethod
    def _document_slot_in(cls, text: str) -> str:
        """The single document a text names; "" when it names none or several.

        Ambiguity is evidence, not a tie to break: a step page that mentions
        both the CV and the cover letter has told us nothing.
        """
        found = cls._document_slots_in(text)
        return next(iter(found)) if len(found) == 1 else ""

    #: A heading has to ASK for the document, not merely contain its name.
    #: Without this, the h1 of a photography advert ("Senior Photo Editor")
    #: reads as a photo-upload step and blocks the CV on an ordinary form.
    _DOCUMENT_REQUEST_WORDS: tuple[str, ...] = (
        "upload", "attach", "add", "confirm", "provide", "choose", "select",
        "drag", "drop", "share", "include", "your", "please", "hochladen",
        "hinzufugen", "bestatigen", "ihren", "ihre", "deine", "votre",
        "telecharger", "ajouter", "tu ", "su ", "yukle", "ekle",
    )

    @classmethod
    def _document_slot_requested_in(cls, text: str) -> str:
        """The document a heading is ASKING for, as opposed to mentioning."""
        blob = normalize_text(text)
        if not any(word.strip() in blob for word in cls._DOCUMENT_REQUEST_WORDS):
            return ""
        return cls._document_slot_in(blob)

    def _page_document_slot(self) -> str:
        """Which single document this application STEP is asking for.

        "" for an ordinary form. Only two signals are trusted: the step's own
        URL tail and its main heading. Body text is deliberately ignored --
        a step page keeps the finished steps drawn in its progress bar, and on
        join.com that is exactly the wording ("CV / Resume") that reached the
        bare dropzone on ``/apply/coverLetter`` as its label and got the
        applicant's CV uploaded as their cover letter.

        The heading has to ask for a document rather than merely name one, so
        the job title an ATS renders as its h1 decides nothing. The read is
        cached against the URL plus the last DOM signature taken by
        ``extract_fields``, so a step transition that does not change the URL
        still invalidates it.
        """
        try:
            url = str(getattr(self._scope, "url", "") or self.page.url or "")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_page_document_slot")
            return ""

        # The URL tail is free to read and survives any DOM churn.
        tail = " ".join(urlsplit(url).path.split("/")[-2:])
        tail = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", tail)
        tail = re.sub(r"[_\-.+]+", " ", tail)
        slot = self._document_slot_in(tail)
        if slot:
            return slot

        key = (url, self._last_dom_signature)
        cached = self._page_document_slot_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        try:
            heading = str(self._scope.evaluate(self._PAGE_HEADING_JS) or "")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_page_document_slot")
            return ""
        slot = self._document_slot_requested_in(heading)
        self._page_document_slot_cache = (key, slot)
        return slot

    def _control_own_document_slot(self, field: DetectedField) -> str:
        """The document THIS control names through its own accessible name.

        Deliberately narrower than every other label read in this file: only an
        associated ``<label for>``, an ``aria-label`` or an ``aria-labelledby``
        counts. Surrounding text is excluded on purpose -- it is precisely the
        wording a step page leaves on screen for the steps already finished, so
        admitting it here would let the bug defeat its own fix.

        "" for a bare dropzone, which is the point: a control that states no
        name of its own is described by the step it is on.
        """
        if not field.key:
            return ""
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return ""
            own = target.evaluate(
                r"""
                node => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const bits=[clean(node.getAttribute('aria-label'))];
                  if(node.id){
                    const l=document.querySelector(`label[for="${CSS.escape(node.id)}"]`);
                    if(l) bits.push(clean(l.innerText||l.textContent));
                  }
                  clean(node.getAttribute('aria-labelledby')).split(' ')
                    .filter(Boolean)
                    .forEach(id=>{
                      const el=document.getElementById(id);
                      if(el) bits.push(clean(el.innerText||el.textContent));
                    });
                  return clean(bits.filter(Boolean).join(' ')).slice(0,160);
                }
                """
            ) or ""
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_control_own_document_slot")
            return ""
        return self._document_slot_in(str(own))

    def _file_slot(self, field: DetectedField) -> str:
        """Which document an upload control is asking for.

        The label-derived answer is then checked against the step the control
        lives on, so the receipt, the operation key and the file actually
        uploaded can never disagree about what this control is.
        """
        slot = self._file_slot_from_label(field)

        # A step page dedicated to one document owns every control on it that
        # does not speak for itself. Observed on join.com: /apply/coverLetter
        # still draws the finished "CV / Resume" step in its progress bar, that
        # wording reached the bare dropzone as its label, and the CV was
        # uploaded as the applicant's cover letter. Only a non-CV step
        # overrides -- the CV is already the fallback for an ambiguous control,
        # so a CV step needs no help and must never pull another document into
        # its place.
        page_slot = self._page_document_slot()
        if page_slot in ("", "resume") or page_slot == slot:
            return slot
        resolved = self._control_own_document_slot(field) or page_slot
        if resolved != slot:
            obs.event(
                "file.slot_overridden",
                label=field.label,
                detected=slot,
                page=page_slot,
                used=resolved,
            )
        return resolved

    @staticmethod
    def _file_slot_from_label(field: DetectedField) -> str:
        """Classify upload controls without conflating Photo/CV ``Add File``.

        Strong own-label semantics still win. If the control label is generic,
        use the nearest extracted context so two identical ``Add File`` buttons
        in Photo and CV sections receive different application-session receipts.
        """
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:600])
        def contains(text: str, tokens: tuple[str, ...]) -> bool:
            for token in tokens:
                if token == "cv":
                    if re.search(r"(^|\s)cv($|\s)", text):
                        return True
                elif token in text:
                    return True
            return False

        resume_tokens = (
            "resume", "curriculum vitae", "lebenslauf", "upload cv", "upload your cv",
            "upload resume", "upload your resume", "resume/cv", "cv upload", "cv",
        )
        cover_tokens = (
            "cover letter", "motivation letter", "anschreiben", "motivationsschreiben",
            "lettre de motivation", "lettera di presentazione", "carta de presentacion",
            "motivatiebrief", "personligt brev",
        )
        attachment_tokens = (
            "additional file", "additional files", "attachment", "attachments",
            "supporting document", "supporting documents", "other document",
            "other documents", "optional document", "application document",
            "application documents",
        )
        photo_tokens = (
            "photo", "foto", "profile picture", "profile photo", "headshot",
            "portrait", "passport photo", "candidate photo",
        )
        blocked_tokens = (
            "certificate", "certificat", "reference", "referenz", "diploma",
            "transcript", "portfolio sample", "zeugnis",
        )

        if contains(label, resume_tokens):
            return "resume"
        if contains(label, cover_tokens):
            return "cover"
        if contains(label, attachment_tokens):
            return "attachment"
        if contains(label, photo_tokens):
            return "photo"
        if contains(label, blocked_tokens):
            return "blocked"

        generic_label = (
            not label
            or label in {
                "add file", "upload", "upload file", "choose file", "browse",
                "file", "document", "attachment",
            }
        )
        if generic_label:
            # Broad containers can contain Photo + Resume + Cover controls at
            # once. Multiple semantic hits are ambiguity evidence, not a reason
            # to pick whichever keyword happens to be checked first.
            hits = {
                slot for slot, tokens in (
                    ("resume", resume_tokens), ("cover", cover_tokens),
                    ("attachment", attachment_tokens), ("photo", photo_tokens),
                    ("blocked", blocked_tokens),
                ) if contains(context, tokens)
            }
            if len(hits) == 1:
                return next(iter(hits))
        return "generic"

    def _file_evidence_present(self, field: DetectedField, answer: str | Path) -> bool:
        """Detect a persisted upload even when the native file input is cleared."""
        path = Path(str(answer))
        name = path.name.strip()
        if not name:
            return False
        try:
            return bool(
                self._scope.evaluate(
                    r"""
                    ({key, filename}) => {
                        const clean=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                        const wanted=clean(filename);
                        const node=document.querySelector(`[data-eaa-field="${CSS.escape(key)}"]`);
                        if(node?.files?.length){
                            return [...node.files].some(file=>clean(file.name)===wanted);
                        }
                        let current=node;
                        for(let depth=0; current && depth<6; depth++, current=current.parentElement){
                            const text=clean(current.innerText || current.textContent || '');
                            if(text.includes(wanted)) return true;
                        }
                        // Global body filename evidence is only safe when the page
                        // has a single file input. With multiple Resume/Cover/
                        // Additional-file controls, a filename rendered for one slot
                        // must not mark every other blank file control as answered.
                        const fileControls=[...document.querySelectorAll('input[type="file"]')];
                        if(fileControls.length > 1 && node) return false;
                        const body=clean(document.body?.innerText || '');
                        if(body.includes(wanted)) return true;
                        const dot=wanted.lastIndexOf('.');
                        const stem=dot>0 ? wanted.slice(0,dot) : wanted;
                        const ext=dot>0 ? wanted.slice(dot) : '';
                        if(stem.length>=12){
                            const prefix=stem.slice(0,7);
                            const suffix=stem.slice(-7);
                            if(body.includes(prefix) && body.includes(suffix)
                               && (!ext || body.includes(ext))) return true;
                        }
                        return false;
                    }
                    """,
                    {"key": field.key, "filename": name},
                )
            )
        except Exception:
            return False

    def _apply_persisted_file_evidence(
        self,
        fields: list[DetectedField],
    ) -> list[DetectedField]:
        """Treat an upload slot as answered when its intended filename is visible."""
        for field in fields:
            if field.kind != "file" or field.answered:
                continue
            try:
                answer = self._file_answer(field)
            except Exception:
                answer = None
            if not answer:
                continue
            if (
                self._file_evidence_present(field, answer)
                or self._file_receipt_accepted(field, answer)
            ):
                field.value = Path(str(answer)).name
                field.valid = True
                field.error = ""
        return fields

    def _profile_photo_path(self) -> Path | None:
        raw = str(self.answer_engine.profile.personal.get("photo_file") or "").strip()
        if not raw:
            return None
        path = Path(raw)
        if not path.is_absolute():
            path = self.answer_engine.profile.config.project_root / path
        return path if path.exists() else None

    def _file_answer(self, field: DetectedField) -> str | None:
        """Choose the correct artifact for one upload control.

        The field's OWN label wins over surrounding section text.  Several ATS
        pages place Resume, Additional files and Cover letter in the same large
        container; concatenating that context previously caused an explicit
        "Upload CV" control to receive a cover-letter document.
        """
        if field.kind != "file":
            return None

        slot = self._file_slot(field)

        # Slot classification is conflict-aware: a generic Browse button inside
        # a large Photo+Resume wrapper remains generic instead of inheriting CV.
        chosen: Path | None = None
        if slot == "resume":
            chosen = Path(str(self.files.resume))
        elif slot == "cover":
            chosen = Path(str(self.files.cover_letter_file)) if self.files.cover_letter_file else None
        elif slot == "photo":
            photo = self._profile_photo_path()
            chosen = Path(str(photo)) if photo else None
        elif slot == "blocked":
            chosen = None
        elif slot == "attachment":
            if self.files.cover_letter_file:
                chosen = Path(str(self.files.cover_letter_file))
            elif field.required:
                chosen = Path(str(self.files.resume))
        elif field.required:
            # A completely generic required file input is most likely the
            # primary application document. Optional generic controls are left
            # alone rather than spraying files into arbitrary attachment slots.
            chosen = Path(str(self.files.resume))

        if chosen is None:
            return None
        acceptable = self._document_in_accepted_format(chosen, field)
        return str(acceptable) if acceptable else None

    def _document_in_accepted_format(
        self, document: Path, field: DetectedField
    ) -> Path | None:
        """The same document in a shape this upload control will take.

        join.com's cover-letter dropzone declares ``accept=".pdf"`` and the
        applicant's letters ship as ``.docx``, so the upload was refused, the
        operation deferred, and two applications went to two employers with no
        cover letter at all. The letter's text is readable without any
        dependency, and a PDF carrying that text is the same document -- so
        render one rather than sending nothing.

        The decision happens HERE, while the answer is being chosen, so the
        upload receipt, the operation key and the file actually sent all name
        the same file. Deciding it at the point of upload would leave the
        verification pass hunting the page for a filename it never sent.
        """
        accept = str(field.accept or "").casefold().strip()
        if not accept or self._file_allowed_by_accept(document, accept):
            return document
        # Only PDF is worth synthesising: it is the one format every ATS takes
        # and the one this renderer can produce faithfully.
        if not self._file_allowed_by_accept(Path("letter.pdf"), accept):
            print(
                f"      [UPLOAD-FORMAT] {str(field.label)[:40]}: accept={accept} "
                f"kabul etmiyor, PDF de kabul edilmiyor -> dosya gonderilmedi"
            )
            obs.event(
                "file.format_unsupported",
                field=str(field.key or ""),
                label=str(field.label or "")[:120],
                accept=accept[:160],
                document=document.name,
                level="WARNING",
            )
            return None
        rendered = pdf_rendition(document)
        if rendered is None:
            return None
        print(
            f"      [UPLOAD-FORMAT] {document.name} -> {rendered.name} "
            f"(accept={accept})"
        )
        obs.event(
            "file.rendered_as_pdf",
            field=str(field.key or ""),
            label=str(field.label or "")[:120],
            accept=accept[:160],
            source=document.name,
            rendered=rendered.name,
        )
        return rendered

    def try_resume_upload_via_button(self) -> bool:
        """Handle lazy/custom Resume/CV upload widgets without unbounded crawling.

        V65 root fix: the previous implementation inspected up to 300 clickable
        nodes through Playwright and, for EACH one, read up to four ancestors with
        300ms calls. A busy career page could therefore spend minutes here after
        Page Supervisor had already said "application_form", making the process
        look frozen before [ORDERED] ever appeared.

        Candidate discovery now happens in ONE browser-side DOM pass per scope.
        Only a small tagged shortlist is crossed back into Playwright, and every
        chooser/click/upload wait is explicitly bounded.
        """
        self._check_cancelled()
        # Never go looking for a CV slot on a step that is asking for another
        # document. The scoring below reads up to six ancestors, and on a
        # dedicated cover-letter step those ancestors contain the finished
        # "CV / Resume" step from the progress bar.
        if self._page_document_slot() not in ("", "resume"):
            return False
        resume_name = Path(str(self.files.resume)).name
        if self._file_upload_receipts.get("resume", "").casefold() == resume_name.casefold():
            if "file:resume" not in self._logged_suppressed_operations:
                print(
                    "      ✓ Resume/CV: proactive upload already completed; "
                    "duplicate upload suppressed"
                )
                self._logged_suppressed_operations.add("file:resume")
            return True

        scopes = [self.page, *[f for f in self.page.frames if f is not self.page.main_frame]]
        for scope_index, scope in enumerate(scopes):
            self._check_cancelled()
            marker = f"data-eaa-resume-upload-v65-{scope_index}"
            root_marker = f"data-eaa-resume-root-v72-{scope_index}"
            try:
                count = int(scope.evaluate(
                    r"""
                    ({marker, rootMarker}) => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden'
                          && r.width>18 && r.height>14
                          && !el.disabled && el.getAttribute('aria-disabled')!=='true';
                      };
                      const ownText=el=>clean([
                        el.innerText, el.textContent, el.value,
                        el.getAttribute('aria-label'), el.getAttribute('title')
                      ].filter(Boolean).join(' '));
                      const resumeRx=/\b(resume|cv|curriculum vitae)\b/i;
                      const actionRx=/\b(upload|choose|attach|add|browse|select|drop|drag)\b/i;
                      const fileRx=/\.(pdf|docx?|rtf)\b/i;
                      const foreignSlotRx=/\b(photo|foto|profile picture|profile photo|headshot|portrait|passport photo|cover letter|motivation letter|additional files?|supporting documents?|certificate|diploma|transcript)\b/i;
                      document.querySelectorAll(`[${marker}]`).forEach(el=>el.removeAttribute(marker));
                      document.querySelectorAll(`[${rootMarker}]`).forEach(el=>el.removeAttribute(rootMarker));
                      const nodes=[...document.querySelectorAll(
                        'button,[role="button"],a,label,[tabindex],input[type="button"]'
                      )].filter(visible);
                      const scored=[];
                      for(const el of nodes){
                        const own=ownText(el);
                        let semanticRoot=null;
                        let semanticText='';
                        let cur=el;
                        for(let depth=0; cur && depth<6; depth++, cur=cur.parentElement){
                          const t=clean(cur.innerText || cur.textContent || '');
                          if(!t || t.length>=1000 || !resumeRx.test(t)) continue;
                          // The nearest bounded ancestor carrying Resume/CV is
                          // the only admissible semantic slot. If it also names
                          // Photo/Cover/another attachment, ownership is
                          // ambiguous and proactive upload must fail closed.
                          if(foreignSlotRx.test(t) && !resumeRx.test(own)) break;
                          semanticRoot=cur;
                          semanticText=t;
                          break;
                        }
                        if(!semanticRoot && resumeRx.test(own)){
                          semanticRoot=el.parentElement || el;
                          semanticText=own;
                        }
                        if(!semanticRoot) continue;
                        const combined=clean(own+' '+semanticText);
                        if(!resumeRx.test(combined)) continue;
                        if(!(actionRx.test(combined) || /^attach$/i.test(own))) continue;
                        // Already-rendered filename means this widget is done.
                        if(fileRx.test(semanticText)) continue;
                        let score=0;
                        if(resumeRx.test(own)) score+=80;
                        if(actionRx.test(own) || /^attach$/i.test(own)) score+=50;
                        if(resumeRx.test(semanticText)) score+=35;
                        if(/resume\s*\/\s*cv/i.test(semanticText)) score+=20;
                        const r=el.getBoundingClientRect();
                        score += Math.max(0, 20-Math.floor(Math.abs(r.top-innerHeight/2)/100));
                        scored.push({el,root:semanticRoot,score});
                      }
                      scored.sort((a,b)=>b.score-a.score);
                      scored.slice(0,8).forEach((item,i)=>{
                        item.el.setAttribute(marker,String(i));
                        item.root.setAttribute(rootMarker,String(i));
                      });
                      return Math.min(8, scored.length);
                    }
                    """,
                    {"marker": marker, "rootMarker": root_marker},
                ) or 0)
            except Exception:
                count = 0

            if count <= 0:
                continue

            candidates = scope.locator(f'[{marker}]')
            for index in range(min(count, 8)):
                self._check_cancelled()
                loc = candidates.nth(index)
                try:
                    if not loc.is_visible(timeout=180) or not loc.is_enabled(timeout=180):
                        continue
                except Exception:
                    continue

                # Primary path: clicking opens a native file chooser.
                try:
                    with self.page.expect_file_chooser(timeout=1_200) as info:
                        loc.click(force=True, timeout=900)
                    info.value.set_files(str(self.files.resume))
                    for _ in range(5):
                        self._check_cancelled()
                        self.page.wait_for_timeout(180)
                        if self._resume_upload_persisted_anywhere(resume_name):
                            self._file_upload_receipts["resume"] = resume_name
                            return True
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "try_resume_upload_via_button")

                # Secondary path: click reveals/activates a native file input.
                try:
                    loc.click(force=True, timeout=900)
                except Exception:
                    continue
                self.page.wait_for_timeout(120)
                try:
                    # Bind the revealed native input to THIS resume slot. The
                    # v65 fallback iterated every file input on the page, which
                    # could inject the CV into an earlier Photo control.
                    bound_attr = f"data-eaa-resume-input-v72-{scope_index}-{index}"
                    loc.evaluate(
                        r"""
                        (node, payload) => {
                          const root=node.closest(`[${payload.rootMarker}]`);
                          const input=root?.querySelector?.('input[type="file"]');
                          if(input) input.setAttribute(payload.boundAttr,'1');
                        }
                        """,
                        {"rootMarker": root_marker, "boundAttr": bound_attr},
                    )
                    inputs = scope.locator(f'input[type="file"][{bound_attr}]')
                    input_count = min(inputs.count(), 1)
                except Exception:
                    input_count = 0
                for j in range(input_count):
                    self._check_cancelled()
                    inp = inputs.nth(j)
                    try:
                        accept = str(inp.get_attribute("accept") or "")
                        if accept and not self._file_allowed_by_accept(self.files.resume, accept):
                            continue
                        inp.set_input_files(str(self.files.resume), timeout=1_000)
                        for _ in range(5):
                            self._check_cancelled()
                            self.page.wait_for_timeout(180)
                            if self._resume_upload_persisted_anywhere(resume_name):
                                self._file_upload_receipts["resume"] = resume_name
                                return True
                    except Exception:
                        continue
        return False

    def accept_future_opportunity_opt_ins(self) -> int:
        """Enable optional talent-pool/future-role/CV-retention consent.

        This is deliberately separate from marketing communications.  If the
        same control explicitly asks for newsletters, marketing, email updates,
        job alerts, SMS or promotional messages, the communication opt-out wins
        and the control is left unchecked.
        """
        self._check_cancelled()
        scopes: list[Scope] = [self._scope]
        if self._scope is not self.page:
            scopes.append(self.page)
        total = 0
        for scope in scopes:
            try:
                changed = int(scope.evaluate(
                    r"""
                    () => {
                      const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                      const visible=el=>{
                        if(!el) return false;
                        const s=getComputedStyle(el), r=el.getBoundingClientRect();
                        return s.display!=='none' && s.visibility!=='hidden' && r.width>=0 && r.height>=0;
                      };
                      const futureRx=/(talent\s*pool|talent\s*community|talent\s*network|future positions?|future job opportunities|future opportunities|future roles?|other suitable positions|other suitable roles|consider(?:ed)? me for future|retain my (?:cv|resume)|keep my (?:cv|resume|application|details|profile)|store my (?:cv|resume|application)|(?:12|24) months)/i;
                      const communicationRx=/(newsletter|marketing|promotional|stay up to date|follow company|job alerts?|job notifications?|email updates?|email notifications?|receive emails?|send me emails?|email me|email communications?|promotional emails?|sms updates?|text messages?)/i;
                      let count=0;
                      for(const el of document.querySelectorAll('input[type="checkbox"], [role="checkbox"]')){
                        const clickable=el.closest('label') || el;
                        if(!visible(clickable)) continue;
                        const id=el.id || '';
                        const explicit=id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
                        const wrapper=el.closest('label,fieldset,[role="group"],[class*="field" i],[class*="form" i],div') || el.parentElement;
                        const text=clean([
                          explicit?.innerText,
                          clickable?.innerText,
                          el.getAttribute('aria-label'),
                          wrapper?.innerText
                        ].filter(Boolean).join(' ')).slice(0,2200);
                        if(!futureRx.test(text)) continue;
                        if(communicationRx.test(text)) continue;
                        const checked=el.matches('input') ? !!el.checked : el.getAttribute('aria-checked')==='true';
                        if(checked) continue;
                        try { clickable.click(); } catch(_) { try { el.click(); } catch(__) { continue; } }
                        const nowChecked=el.matches('input') ? !!el.checked : el.getAttribute('aria-checked')==='true';
                        if(nowChecked) count++;
                      }
                      return count;
                    }
                    """
                ) or 0)
                total += changed
            except Exception:
                continue
        if total:
            self.page.wait_for_timeout(60)
        return total

    def clear_marketing_opt_ins(self) -> int:
        try:
            return int(
                self._scope.evaluate(
                    r"""
                    () => {
                      const rx = /(newsletter|marketing|stay up to date|follow company|job alerts|job notifications|email updates|email notifications|receive emails|send me emails|email me|email communications|promotional|promotional emails|sms updates|text messages)/i;
                      let changed = 0;
                      for (const checkbox of document.querySelectorAll('input[type="checkbox"]')) {
                        const label = (checkbox.id ? document.querySelector(`label[for="${CSS.escape(checkbox.id)}"]`) : null) || checkbox.closest('label');
                        const text = String(label?.innerText || checkbox.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                        if (checkbox.checked && rx.test(text)) {
                          checkbox.click();
                          changed++;
                        }
                      }
                      return changed;
                    }
                    """
                )
            )
        except Exception:
            return 0

    def handle_structured_history(self) -> bool:
        """Advance legacy ATS work/education card editors deterministically.

        Taleo and similar ATSes expose an inline editor that must be saved before
        the page-level Next arrow becomes actionable.  They may also require an
        explicit "Add Education" click before those fields exist in the DOM.
        """
        self._check_cancelled()
        try:
            body = normalize_text(self.page.locator("body").inner_text(timeout=1200))
        except Exception:
            body = ""

        # If a work/education editor is open and all required visible fields are
        # answered, commit the card with its local Save button.
        try:
            saves = self.page.get_by_role("button", name=re.compile(r"^save$", re.I))
            for i in range(min(saves.count(), 12)):
                self._check_cancelled()
                btn = saves.nth(i)
                if not btn.is_visible() or not btn.is_enabled():
                    continue
                try:
                    nearby = normalize_text(btn.evaluate("el => (el.closest('section,fieldset,.form-group,.card,[class*=history],[class*=experience]') || el.parentElement)?.innerText || ''"))
                except Exception:
                    nearby = ""
                if any(x in nearby for x in ("employment history", "work history", "education history", "title", "company name", "school", "degree")):
                    unresolved = [f for f in self.extract_fields() if f.required and not f.answered and abs(f.top - float(btn.bounding_box()["y"] if btn.bounding_box() else 0)) < 900]
                    if unresolved:
                        continue
                    btn.click()
                    self.page.wait_for_timeout(450)
                    return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "handle_structured_history")

        # Required history section not instantiated yet -> reveal it.
        reveal_patterns = []
        work_required = any(token in body for token in (
            "additional work history is required", "employment history",
            "work experience is required", "employment experience is required",
            "please add work experience", "please add employment",
        ))
        education_required = any(token in body for token in (
            "additional education history is required", "education history",
            "education is required", "please add education",
        ))
        if work_required:
            reveal_patterns.append(re.compile(
                r"^(?:\+\s*)?add(?: another)? (?:work experience|work history|employment|employment history|experience)$",
                re.I,
            ))
        if education_required:
            reveal_patterns.append(re.compile(
                r"^(?:\+\s*)?add(?: another)? (?:education|education history|school|degree)$",
                re.I,
            ))
        for rx in reveal_patterns:
            try:
                loc = self.page.get_by_role("button", name=rx)
                for i in range(min(loc.count(), 6)):
                    self._check_cancelled()
                    btn = loc.nth(i)
                    if btn.is_visible() and btn.is_enabled():
                        btn.click()
                        self.page.wait_for_timeout(450)
                        return True
            except Exception:
                continue

        # V95 PROFILE-DRIVEN EDUCATION COLLECTION. Open one locally-owned
        # education card only when the canonical row is not already visible or
        # rendered as a saved card. Oracle/Siemens often pre-populate history
        # from the uploaded CV; in that state an always-visible "Add another"
        # button must not create duplicates.
        education_rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("education") or [])
            if isinstance(row, dict) and str(row.get("school") or "").strip()
        ]
        education_attempt = int(self._repeatable_expand_attempts.get("education", 0) or 0)
        education_limit = min(len(education_rows), 3)
        if education_rows and education_attempt < education_limit:
            known_schools = [normalize_text(str(row.get("school") or "")) for row in education_rows]
            if known_schools and all(name and name in body for name in known_schools):
                self._repeatable_expand_attempts["education"] = education_limit
            else:
                try:
                    visible_fields = self.extract_fields()
                    open_education_editor = any(
                        classify_intent(
                            item.label, item.context_text,
                            kind=item.kind, options=list(item.options or []),
                        ).startswith("EDUCATION_HISTORY_")
                        and not self._field_effectively_answered(item)
                        for item in visible_fields
                    )
                except Exception:
                    open_education_editor = False
                if not open_education_editor:
                    opened = False
                    try:
                        button = self.page.get_by_role(
                            "button",
                            name=re.compile(
                                r"^(?:\+\s*)?add(?: another)? (?:education|education history|school|degree)$",
                                re.I,
                            ),
                        ).first
                        if button.count() and button.is_visible(timeout=300) and button.is_enabled(timeout=300):
                            button.click()
                            self.page.wait_for_timeout(450)
                            opened = True
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "handle_structured_history")
                    if not opened:
                        # Workday's button says only "Add". The named matcher
                        # above finds nothing, so the degree was never entered
                        # on a form that warns in bold that an unreviewed
                        # profile loses the opportunity.
                        self._scope = self._select_scope()
                        opened = (
                            self._mark_section_add_button("education")
                            and self._click_section_add_button("education")
                        )
                    if opened:
                        self._repeatable_expand_attempts["education"] = education_attempt + 1
                        self._invalidate_dom_generation("education row opened")
                        print(
                            f"      [COLLECTION] education row opened: "
                            f"{education_attempt + 1}/{education_limit}"
                        )
                        return True

        # V91 PROFILE-DRIVEN WORK COLLECTION. Modern career pages may expose a
        # bare "Add" button under Work Experience even when no validation text
        # says the section is required. Expand only that locally-owned button,
        # one row at a time, while canonical CV rows remain. Never click a
        # document-wide Add or an Education/Add-another control.
        profile_rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("work_experience") or [])
            if isinstance(row, dict) and str(row.get("company") or "").strip()
        ]
        work_attempt = int(self._repeatable_expand_attempts.get("work_history", 0) or 0)
        known_companies = [normalize_text(str(row.get("company") or "")) for row in profile_rows]
        visible_fields = self.extract_fields()
        employer_fields = [field for field in visible_fields if classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(field.options or []),
        ) == "WORK_HISTORY_EMPLOYER"]
        represented = [normalize_text(field.value) for field in employer_fields if field.value]
        # input.value is absent from innerText. Count the actual editor values
        # as well as saved cards, otherwise inline collections keep adding rows.
        all_present = bool(known_companies) and all(
            represented.count(name) >= known_companies.count(name)
            or (name in body and not employer_fields)
            for name in known_companies
        )
        if all_present:
            return False
        if not profile_rows or work_attempt >= len(profile_rows):
            return False
        try:
            open_work_editor = any(
                classify_intent(
                    field.label, field.context_text,
                    kind=field.kind, options=list(field.options or []),
                ).startswith("WORK_HISTORY_")
                and not self._field_effectively_answered(field)
                and (field.required or self._repeatable_work_history_answer(visible_fields, field) is not None)
                for field in visible_fields
            )
            if open_work_editor:
                return False
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "handle_structured_history")
        # The same heading walk that now opens Education and Languages: this
        # section proved it works on a live Workday form, and the other two
        # had their own weaker matchers that found nothing.
        if not self._mark_section_add_button("work_history"):
            return False
        if not self._click_section_add_button("work_history"):
            return False
        self._repeatable_expand_attempts["work_history"] = work_attempt + 1
        self._invalidate_dom_generation("work-history row opened")
        print(
            f"      [COLLECTION] work-history row opened: "
            f"{work_attempt + 1}/{len(profile_rows)}"
        )
        return True

    def fill_cover_letter_textareas(self) -> int:
        """Fill only an explicit cover-letter LONG-TEXT control.

        V62 and older matched the whole surrounding container and even allowed
        ordinary ``text`` inputs. On BambooHR a large section contained both
        Address and Cover Letter, so the cover letter was written into Address.
        The contract is now fail-closed: textarea/rich-text only, and the field's
        own label must explicitly describe a cover/motivation letter.
        """
        text = self.answer_engine.profile.cover_letter_text(
            company=self.job.company, title=self.job.title
        )
        changed = 0
        for field in self.extract_fields():
            if field.kind != "textarea" or field.answered:
                continue
            # Keep the V63 own-label audit point explicit even though the
            # multilingual/domain decision is centralized in the shared V74
            # predicate below.
            own_label = normalize_text(field.label)
            if not own_label and not field.context_text:
                continue
            if not self._is_cover_letter_field(field):
                continue
            if self._semantic_profile_kind(field) == "street_address":
                continue
            self.fill_field(field, text)
            changed += 1
        return changed

    def _verify_field(self, original: DetectedField) -> DetectedField | None:
        matched: DetectedField | None = None
        for attempt in range(2):
            refreshed = self.extract_fields()
            matched = self._match_field(refreshed, original)
            if matched is None:
                return None

            # Any non-empty fresh value should be returned immediately to the
            # caller, which verifies it against the EXPECTED answer. Waiting on
            # ``field.answered`` here caused correct text values to be retried
            # because some ATS wrappers expose stale/shared validity metadata.
            if str(matched.value or "").strip():
                return matched

            if self._field_effectively_answered(matched):
                return matched
            if attempt == 0:
                self.page.wait_for_timeout(90)
        return matched

    def _match_field(
        self, fields: list[DetectedField], original: DetectedField
    ) -> DetectedField | None:
        exact = [field for field in fields if field.fingerprint == original.fingerprint]
        if exact:
            return exact[0]
        # Rerender fallback: compare stable operation identity before falling
        # back to label-only matching. This tolerates framework node replacement
        # without accidentally binding a repeated Country/Name label elsewhere.
        try:
            original_key = self._operation_key(original)
            op_same = [field for field in fields if self._operation_key(field) == original_key]
            if len(op_same) == 1:
                return op_same[0]
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_match_field")
        same = [
            field
            for field in fields
            if normalize_text(field.label) == normalize_text(original.label)
            and field.kind == original.kind
        ]
        if len(same) == 1:
            return same[0]
        return min(same, key=lambda field: abs(field.top - original.top)) if same else None

    @staticmethod
    def _repair_extracted_label(
        label: str,
        *,
        kind: str,
        semantic_hint: str,
        context: str,
        error: str = "",
        page_slot: str = "",
    ) -> str:
        raw = re.sub(r"\s+", " ", label or "").strip()
        hint = re.sub(r"[_\-]+", " ", semantic_hint or "")
        hint = re.sub(r"([a-z])([A-Z])", r"\1 \2", hint)
        hint_n = normalize_text(hint)
        raw_n = normalize_text(raw)
        error_text = re.sub(r"\s+", " ", error or "").strip()

        # Browser/server validation can name the exact field even when the
        # surrounding HTML label relation is broken.
        error_label = ""
        patterns = (
            r'(?i)please\s+fill\s+in\s+(?:the\s+)?field\s*["\'“”]?([^"\'“”:.]{2,80})',
            r'(?i)(?:field|campo|feld|champ)\s*["\'“”]([^"\'“”]{2,80})["\'“”]\s*(?:is|ist|est|è|es)\s*(?:required|mandatory|erforderlich|obligatoire|obligatorio)',
            r'(?i)\bfield\s+([a-zÀ-ÿ][a-zÀ-ÿ _/\-]{1,60}?)\s+is\s+required\b',
        )
        for rx in patterns:
            match = re.search(rx, error_text)
            if match:
                candidate = re.sub(r"\s+", " ", match.group(1)).strip(" :.-")
                if 2 <= len(candidate) <= 80:
                    error_label = candidate
                    break

        def from_hint() -> str:
            padded = f" {hint_n} "
            rules = (
                (("confirmemail", "confirm email", "repeatemail", "repeat email",
                  "retype email", "email repeated", "email confirmation"), "Email"),
                (("firstname", "first name", "givenname", "given name", "fname",
                  "imie", "imię", "vorname", "prenom", "prénom"), "First Name"),
                (("lastname", "last name", "surname", "familyname", "family name",
                  "lname", "nazwisko", "nachname", "achternaam", "cognome", "apellido"), "Last Name"),
                (("fullname", "full name", "applicant name", "candidate name",
                  "imie i nazwisko", "imię i nazwisko"), "Full Name"),
                (("email", "e mail", "mailaddress", "mail address", "adres e mail",
                  "adres email"), "Email"),
                (("phone", "telephone", "mobile", "tel", "numer telefonu",
                  "telefon komorkowy", "telefon komórkowy"), "Phone Number"),
                (("nationality", "citizenship"), "Nationality"),
                (("countryofresidence", "country of residence", "residencecountry"), "Country of Residence"),
                (("postal", "postcode", "zipcode", "zip code"), "Postal Code"),
                (("province", "state", "region"), "Province / State"),
                (("city", "town", "miasto", "stadt", "ville", "citta", "ciudad"), "City"),
                (("street", "addressline", "address line", "streetaddress"), "Address"),
                (("country",), "Country"),
                (("linkedin",), "LinkedIn URL"),
                (("website", "portfolio", "homepage"), "Website / Portfolio"),
            )
            for markers, value in rules:
                if any(normalize_text(marker) in padded for marker in markers):
                    if value == "Country" and any(x in hint_n for x in ("phone", "dial", "calling", "prefix")):
                        continue
                    return value
            if kind == "email":
                return "Email"
            if kind == "tel":
                return "Phone Number"
            if kind == "url":
                return "Website / URL"
            return ""

        hinted = from_hint()

        # The visible location label owns the field. In the live Avature form,
        # Country/Region was included in semantic_hint and the earlier "region"
        # rule renamed the country dropdown Province / State. Technical hints
        # repair missing labels; they must not replace an unambiguous one.
        location_label = re.sub(r"[^a-z0-9]+", " ", raw_n).strip()
        explicit_locations = {
            "country": "Country", "country region": "Country",
            "country of residence": "Country of Residence",
            "country region of residence": "Country of Residence",
            "state": "Province / State", "province": "Province / State",
            "state province": "Province / State", "province state": "Province / State",
            "city": "City", "city town": "City", "town city": "City",
            "postal code": "Postal Code", "zip code": "Postal Code",
        }
        if location_label in explicit_locations:
            hinted = explicit_locations[location_label]

        # A meaningful visible question owns its control. Weak location-ish
        # data attributes such as ``state`` (often framework state names) must
        # not relabel "Are you currently an employee?" as Province / State.
        explicit_question = bool(
            "?" in raw
            or re.match(
                r"(?i)^(are|do|did|have|has|can|will|would|were|is|was|which|what|how|please select)\b",
                raw,
            )
        )
        weak_location_markers = {
            "Province / State": ("province", "state", "region"),
            "City": ("city", "town"),
            "Country": ("country",),
            "Country of Residence": ("country of residence", "residence country"),
            "Nationality": ("nationality", "citizenship"),
            "Address": ("address", "street"),
            "Postal Code": ("postal", "postcode", "zip"),
        }
        # A QUESTION IS NOT RENAMED AFTER A WORD INSIDE IT.
        #
        # Workday's Application Questions opens with "Do you currently have the
        # right/entitlement to work in the COUNTRY where the job is located?".
        # DOM identity suggested "Country", the sentence contains that word, so
        # `owns_hint` was true and the whole question was replaced by the one
        # word: the classifier locked RESIDENCE_COUNTRY, the policy answered
        # "Türkiye" into a Yes/No control, and when that was refused the model
        # was handed a field called "Country" and told its own reading --
        # WORK_AUTHORIZATION -- was intent drift. A required question with a
        # one-word answer ended the run.
        #
        # Containing a location word is not being one. A question keeps its own
        # words, which is what both the classifier and the model need; a real
        # "Country of residence?" still classifies from that same text.
        if explicit_question and hinted in weak_location_markers:
            hinted = ""

        if error_label:
            repaired_error = FormEngine._clean_label(error_label)
            error_n = normalize_text(repaired_error)
            known = (
                "first name", "last name", "full name", "name", "email", "phone",
                "street", "address", "city", "state", "province", "postal", "zip",
                "country", "nationality", "birthday", "birth date", "date of birth",
                "vorname", "nachname", "adresse", "stadt", "ort", "land",
                "postleitzahl", "geburtsdatum", "geschlecht",
                "prenom", "nom", "telephone", "ville", "pays", "code postal",
                "nome", "cognome", "telefono", "indirizzo", "citta", "paese",
                "nombre", "apellido", "telefono", "direccion", "ciudad", "pais",
                "voornaam", "achternaam", "telefoonnummer", "woonplaats",
                "fornamn", "efternamn", "telefonnummer", "stad",
                "etunimi", "sukunimi", "puhelinnumero", "kaupunki",
                "imie", "nazwisko", "numer telefonu", "miasto",
                "jmeno", "prijmeni", "telefonni cislo", "mesto",
            )
            if any(token in error_n for token in known):
                return repaired_error

        # DOM identity (name/id/autocomplete/data-* attributes) beats a generic
        # or contradictory visual label.
        if hinted:
            generic_raw = raw_n in {
                "", "name", "your name", "value", "answer", "required",
                "field", "text", "input",
            }
            strong_identity = {
                "First Name", "Last Name", "Full Name", "Email", "Phone Number",
                "Postal Code", "Province / State", "City", "Address",
                "Country", "Country of Residence", "Nationality",
                "LinkedIn URL", "Website / Portfolio",
            }
            if generic_raw or hinted in strong_identity:
                return hinted

        raw = re.sub(
            r"^\s*(first name|last name|full name|name|email|e-?mail|phone(?: number)?|"
            r"mobile(?: phone)?|cv\s*/?\s*resume|resume|cv|country|nationality|"
            r"country of residence|linkedin(?: url)?|website|address|city|province|"
            r"postal code|zip code)\s*:\s+.+$",
            lambda m: m.group(1),
            raw,
            flags=re.I,
        ).strip()
        raw_n = normalize_text(raw)

        concepts = (
            "first name", "last name", "full name", " email", "phone", "resume",
            " cv", "eligib", "country", "nationality", "address", "postal", "linkedin",
        )
        concept_hits = sum(1 for x in concepts if x.strip() in raw_n)
        suspicious = (
            len(raw) > 140
            or concept_hits >= 3
            or ("supported file types" in raw_n and ("eligib" in raw_n or "phone" in raw_n))
        )
        if (not raw or suspicious) and hinted:
            return hinted

        if len(raw) > 70:
            first = re.split(r"(?<=[?:])\s+|\s{2,}", raw, maxsplit=1)[0].strip(" :")
            if 2 <= len(first) <= 70:
                raw = first

        if normalize_text(raw) in {"name", "your name", "applicant name", "candidate name"}:
            return "Full Name"
        if kind == "email":
            return "Email"
        if kind == "tel":
            return "Phone Number"
        if kind == "file" and (not raw or len(raw) > 80):
            # An upload control with nothing readable of its own used to be
            # named CV / Resume unconditionally, and _file_slot then handed it
            # the CV. That is how join.com's bare dropzone on
            # /apply/coverLetter received the applicant's CV as their cover
            # letter. Ask the surrounding section first, then the step itself,
            # and only fall back to the CV when neither names another document.
            slot = FormEngine._document_slot_in(context[:600]) or page_slot
            if slot == "cover":
                return "Cover Letter"
            if slot == "photo":
                return "Photo"
            return "CV / Resume"
        return raw

    @staticmethod
    def _clean_label(value: str) -> str:
        value = re.sub(r"\s+", " ", value or "").strip()
        value = re.sub(
            r"\s*(?:\(|\[)?(?:required|pflichtfeld|erforderlich|obligatoire|"
            r"obbligatorio|obligatorio|verplicht|obligatorisk|pakollinen|"
            r"wymagane|povinne|povinné|povinne pole|obligatoriu)(?:\)|\])?\s*$",
            "", value, flags=re.I,
        )
        value = re.sub(r"\s*\*\s*$", "", value)
        return value.strip()
