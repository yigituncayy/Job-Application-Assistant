"""Deciding WHAT to write, from the record and from policy.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant

from ..utils import bool_value, german_profile_name_kind, is_name_prefix

from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..ai.form_agent_v2 import employment_card_context, looks_like_salutation_options
from ..ai.intent_history import applicant_contact_block
from ..ai.form_agent_v2 import plan_from_profile_object
from ..ai.form_agent_v2 import refers_to_prior_employment
from ..ai.intent_classification import asks_for_detail, bare_no_is_asked_for
from ..ai.semantic_base import is_bare_boolean
from ..exceptions import ManualCheckpoint
from ..models import AnswerRequest
from ..models import DetectedField
from ..utils import canonical_country_option
from ..utils import find_option
from ..utils import normalize_text
from ..utils import semantically_equivalent
from pathlib import Path
from typing import Any
import re
from .common import (
    _date_part_option,
    _format_birth_date_for_field,
)
from .constants import FormEngineConstants

from .constants import FormEngineConstants


class AnswerSelectionMixin(FormEngineConstants):
    """Deciding WHAT to write, from the record and from policy."""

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
            # A LIST OF RELATIVES IS A CONFLICT-OF-INTEREST QUESTION. "A family
            # member includes spouses, parents, ... legal guardian" dropped nine
            # ordinary IT jobs as a pupils' form (2026-12-26).
            if re.search(r"\b(?:family members?|immediate family|spouses?|siblings?|relatives?|in laws?|household)\b", text):
                continue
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
        if self._is_cover_letter_field(field) and not self._is_cover_letter_question(field):
            return self.answer_engine.profile.cover_letter_text(
                company=self.job.company,
                title=self.job.title,
                description=self.job.description,
                location=getattr(self.job, "location", ""),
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

    @staticmethod
    def _is_stepper_pseudo_option(value: Any) -> bool:
        token = normalize_text(str(value or ""))
        raw = str(value or "").strip()
        return raw in {"+", "-", "−", "–", "—", "＋"} or token in {
            "increment", "decrement", "increase", "decrease",
            "plus", "minus", "add", "subtract",
            "increase value", "decrease value", "increment value", "decrement value",
        }

    def _should_correct_prefilled(self, field: DetectedField) -> bool:
        """Correct ATS defaults that conflict with authoritative profile facts.

        Sonuç alan+değer başına önbelleklenir.  Bu kontrol ``pending`` liste
        kavrayışı içinde her iterasyonda, cevaplanmış HER alan için
        çalışıyordu ve her çağrı answer-engine + DB sorgusu tetikliyordu:
        30 alanlı bir formda ~600 gereksiz sorgu.  Karar aynı değer için
        değişmediğinden önbellek güvenli.
        """
        # The raw value: "Zoë" and "Zoe" normalise to one key, and they
        # are different answers for a name (see the uncached check).
        cache_key = f"{field.fingerprint}|{str(field.value or '').strip()}"
        cached = self._prefill_decisions.get(cache_key)
        if cached is not None:
            return cached
        decision = self._should_correct_prefilled_uncached(field)
        # A phone's verdict depends on the dial code beside it, which is often
        # chosen AFTER the number is first read: cached as "fine" before
        # Kuehne+Nagel's Country Code said +90, the autofilled 905301234566
        # was never corrected.
        if field.kind != "tel":
            self._prefill_decisions[cache_key] = decision
        return decision

    _START_WORDS_RX = re.compile(
        r"(?i)\b(?:available to start|availability|date available|available date|available from|when (?:are you|can you|could you) (?:available|start)|earliest|(?:desired|preferred|possible|expected|planned) start|eintrittstermin|fr[uü]hester|verf[uü]gbar ab|disponib)")

    def _past_start_date(self, field: DetectedField) -> bool:
        """Is this prefilled availability date (or one part of it) before today?"""
        # The label decides; a bare "Month"/"Year" part borrows only its own
        # question (the context's last segment), never a neighbour's.
        own = str(field.label or "")
        if getattr(field, "date_part", "") or re.fullmatch(r"(?i)\W*(?:month|day|year)\W*", own):
            own += " " + str(field.context_text or "").split(" | ")[-1][:160]
        if re.search(r"(?i)\b(?:employ|experience|education|school|degree|job title|employer|company)\b", own):
            return False
        if not str(field.value or "").strip() or not self._START_WORDS_RX.search(own):
            return False
        if field.kind not in {"date", "text", "select", "combobox"} and not getattr(field, "date_part", ""):
            return False
        try:
            shown = self._scope.locator(f'[data-eaa-field="{field.key}"]').first.evaluate(r"""el => {
              const val = n => String(n.value || n.innerText || '').trim();
              let box = el.parentElement;
              for (let d = 0; box && d < 6; d++, box = box.parentElement) {
                const parts = [...box.querySelectorAll('[data-eaa-field]')];
                if (parts.length >= 3 && parts.length <= 4) return parts.map(val).join(' ');
                if (parts.length > 4) break;
              }
              return val(el);
            }""") or ""
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "prefill.past_start")
            return False
        import datetime as _dt
        text = normalize_text(str(shown))
        months = ["january", "february", "march", "april", "may", "june", "july", "august",
                  "september", "october", "november", "december"]
        when = None
        iso = re.search(r"\b(20\d\d)-(\d{1,2})-(\d{1,2})\b", text)
        if iso:
            when = (int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
        else:
            year = re.search(r"\b(20\d\d)\b", text)
            month = next((i + 1 for i, m in enumerate(months) if re.search(rf"\b{m[:3]}\w*\b", text)), None)
            day = re.search(r"(?<!\d)([0-3]?\d)(?!\d)", re.sub(r"\b20\d\d\b", " ", text))
            if year and month:
                when = (int(year.group(1)), month, int(day.group(1)) if day else 28)
        if not when:
            return False
        try:
            return _dt.date(*when) < _dt.date.today()
        except ValueError:
            return False

    def _draft_misses_a_held_tool(self, field: DetectedField) -> bool:
        """A kept draft's "which of these have you used" list with a held tool unticked.

        PeopleAdmin kept "SharePoint" alone, ticked blind in an earlier run,
        beside Active Directory and Windows Server (2026-12-25).
        """
        if len(field.options or []) < 3 or not re.search(
                r"(?i)\b(?:experience|familiar|worked|proficien\w*|knowledge|skills?)\b.{0,60}\b(?:following|below|apply)\b", str(field.label or "")):
            return False
        tools = [normalize_text(str(t)) for t in list(dict((getattr(self, "profile_data", None) or {}).get("facts") or {}).get("letter_tools") or [])]
        ticked = {normalize_text(v) for v in str(field.value or "").split("||")}
        return any(
            normalize_text(str(o)) not in ticked
            and any(len(t) >= 3 and re.search(rf"\b{re.escape(t)}\b", normalize_text(str(o))) for t in tools)
            for o in field.options)

    def _should_correct_prefilled_uncached(self, field: DetectedField) -> bool:
        if field.answered and field.kind == "checkbox_group" and self._draft_misses_a_held_tool(field):
            print(f"      [PREFILL] taslakta eksik işaretli araç listesi: {str(field.label or '')[:60]}")
            return True
        if not field.answered or field.kind in {"file", "password", "checkbox_group"}:
            return False
        # "OTHER" IS A PARSER'S SHRUG, NOT THE DEGREE. Paylocity's CV reader left
        # "Degree Obtained: Other" over a list with a Bachelor's row, and it was
        # accepted unread (2026-12-25). The list is opened once and asked.
        if field.kind in {"select", "combobox"} and normalize_text(str(field.value or "")) in {"other", "others"} \
                and self._repeat_field_role("education", field) == "degree":
            from ..ai.option_matching import degree_option
            try:
                rows = [str(o) for o in (field.options or self._discover_live_options(field) or [])]
                own = degree_option(rows, dict(self.profile_data or {}), {}) if rows else None
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "prefill.degree_other")
                own = None
            if own and normalize_text(str(own)) not in {"other", "others"}:
                print(f"      [PREFILL] Degree: 'Other' yerine listedeki '{own}'")
                return True
        # THE SUBMIT GATE REFUSES THIS VALUE, SO IT IS REWRITTEN HERE. The gate
        # (hard_gate) stopped Cpl on "Yes, I am an Irish citizen" while this
        # check called the same row answered; one reader for both.
        if field.kind in {"select", "combobox", "radio"} and str(field.value or "").strip():
            try:
                from .answer_selection import _false_legal_claim
                if _false_legal_claim(self, field, str(field.value)):
                    print(f"      [LEGAL] sayfadaki '{str(field.value)[:50]}' doğru değil; yeniden cevaplanıyor: {str(field.label or '')[:60]}")
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "prefill.false_legal")
        # A START DATE THE SITE REMEMBERED CAN BE IN THE PAST. J.D. Irving's
        # Oracle profile kept "December 1 2026" from an earlier application and
        # it went out on 2026-12-21 (Month/Day/Year boxes read as answered).
        if field.kind in {"text", "textarea"} and not field.required:
            from .answer_selection import _NO_SUCH_HISTORY
            if _NO_SUCH_HISTORY.search(str(field.label or "")) and not str(field.label or "").strip().endswith("?") \
                    and not re.fullmatch(r"(?i)\W*(?:n/?a|none|not applicable|-+)\W*", str(field.value or "")):
                return True
        # A draft kept a sentence in rexx's number box "Degree of disability"
        # and Send was refused for it again (2026-12-25).
        if field.kind in {"text", "number"} and re.search(r"[^\W\d_]", str(field.value or "")) and re.search(
            r"(?i)^\W*(?:degree|percentage|grade|level) of (?:severe )?disability\b|\bgrad der (?:schwer)?behinderung\b",
            str(field.label or ""),
        ):
            return True
        from .answer_selection import _link_without_scheme
        if _link_without_scheme(field):
            return True
        if self._past_start_date(field):
            print(f"      [START-DATE] önceden dolu tarih geçmişte; yeniden cevaplanıyor: {str(field.label or '')[:60]}")
            return True
        # A REMEMBERED ANSWER THE RECORD DENIES. Microsoft's profile keeps the
        # last application's answers; "Have you ever worked with Microsoft as
        # ... intern, vendor ...?" came back prefilled Yes (2026-10-28).
        if field.kind in {"select", "combobox", "radio"} and str(field.value or "").strip():
            try:
                from ..ai.answer_truth import expected_yes_no, polarity

                verdict = expected_yes_no(str(field.label or ""), getattr(self, "profile_data", None) or {})
                shown = polarity(str(field.value or ""))
                if verdict and shown in {"yes", "no"} and shown != verdict[0]:
                    print(f"      [TRUTH-RECORD] önceden dolu '{field.value}' kayda aykırı: {str(field.label or '')[:70]}")
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "prefill.record_truth")
        # A DRAFT THE SITE KEPT IS NOT HIS RECORD. Revolut stores every
        # application's answers: a failed write left "Arts/design" as faculty
        # and "Winner of STEM-related olympiads" under an awards question, and
        # each later run read both as answered. A record list whose shown row
        # differs from the policy's own pick (or claims a prize) is re-answered.
        if field.kind in {"select", "combobox"} and str(field.value or "").strip():
            try:
                intent = classify_intent(str(field.label or ""), str(field.context_text or ""),
                                         kind=field.kind, options=list(field.options or []))
                shown = normalize_text(str(field.value or ""))
                if re.search(r"(?i)olympiad|competition", str(field.label or "")) and re.search(
                        r"\b(winner|won|medal|finalist|prize|laureate|participant|participated)\b", shown):
                    print(f"      [TRUTH-RECORD] önceden dolu '{field.value}' kayıtta yok: {str(field.label or '')[:70]}")
                    return True
                if intent in {"EDUCATION_DISCIPLINE", "EDUCATION_SCHOOL", "EDUCATION_DEGREE_NAME"}:
                    probe = field if field.options else self._agent_prepare_field(field)
                    plan = (self._agent_policy_plan(probe) or {}) if probe.options else {}
                    wanted = str(plan.get("value") or "")
                    # The box's own row outranks the general rule: "Computer
                    # Science" was written by the row, called wrong by the rule
                    # ("Engineering") and written again (Greenhouse, 2026-12-26).
                    own = self._repeat_row_answer(probe, observe_only=True)
                    if own and own[0] == "answer" and own[1]:
                        wanted = str(own[1])
                    if intent == "EDUCATION_DISCIPLINE":
                        from .answer_selection import major_not_listed
                        if major_not_listed(self, probe):
                            print(f"      [TRUTH-RECORD] önceden dolu '{field.value}' kayıtta yok: {str(field.label or '')[:70]}")
                            return True
                    if str(plan.get("action") or "") == "select_option" and wanted and normalize_text(wanted) != shown:
                        print(f"      [TRUTH-RECORD] önceden dolu '{field.value}' kayda aykırı ({wanted}): {str(field.label or '')[:70]}")
                        return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "prefill.record_list")
        # A PAY CURRENCY THE SITE DEFAULTED (Keka: "Current Salary" USD on an
        # İstanbul role; the expected salary's currency mirrors it, so 95,000
        # went out as dollars) is re-answered in the job country's money.
        if field.kind in {"select", "combobox"}:
            shown = normalize_text(str(field.value or "")).strip()
            if re.fullmatch(r"[a-z]{3}", shown) and re.search(
                r"salary|compensation|\bpay\b|gehalt|maas|ucret|wage",
                normalize_text(f"{field.label} {str(field.context_text or '')[:200]}"),
            ):
                try:
                    from app.country_pay import annual_for, country_of
                    local = str(annual_for(country_of(str(getattr(self.job, "location", "") or "")))[1] or "").casefold()
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "prefill.pay_currency")
                    local = ""
                if local and shown != local:
                    return True
        # THE NAME IS WRITTEN AS THE PROFILE SPELLS IT. A CV parser fills
        # "Zoë" (or "ZOE", or "Zoe Sample" in First name); normalised it
        # equals "Zoe", so the box counted as answered and was never
        # written -- and some portals reject the ğ. The applicant's rule:
        # the program always types the name itself.
        if field.kind in {"text", ""} and self._semantic_profile_kind(field) in {
            "first_name", "last_name", "full_name", "full_name_last_first",
        }:
            wanted = str(self._deterministic_profile_answer(field) or "")
            shown = re.sub(r"\s+", " ", str(field.value or "")).strip()
            return bool(wanted) and shown != re.sub(r"\s+", " ", wanted).strip()
        # A MIDDLE NAME HE DOES NOT HAVE. UltiPro's CV parser put the surname
        # in "Middle" (Germain: Zoe / Sample / Sample) and it was sent.
        if (
            field.kind in {"text", ""} and not field.required
            and self._semantic_profile_kind(field) == "middle_name"
            and str(field.value or "").strip()
            and not str(self._deterministic_profile_answer(field) or "").strip()
        ):
            return True
        # A SIGNATURE/DATE BOX WITHOUT A DATE IS UNSIGNED: Astreya's "Date:"
        # kept a model's "No" across every pass.
        if field.kind in {"text", "textarea", ""} and not re.search(r"\b(19|20)\d{2}\b", str(field.value or "")):
            from ..ai.intent_classification import classify_intent as _classify

            if _classify(field.label, field.context_text, kind=field.kind) in {"SIGNATURE_BLOCK", "SIGNATURE_DATE"}:
                return True
        # A CITY BOX THAT DOES NOT NAME THE CITY IS WRONG: a parser or a model
        # left "Kadikoy, Saricam, Adana, Turkey" in Noesis' Concelho.
        if field.kind in {"text", "combobox"} and self._semantic_profile_kind(field) == "city":
            wanted = normalize_text(str(self._deterministic_profile_answer(field) or ""))
            shown = normalize_text(str(field.value or ""))
            if wanted and shown and wanted.split(",")[0].strip() not in shown:
                return True
        # A PREFILLED SENTENCE IS HELD TO THE RECORD LIKE A NEW ONE. A degree
        # the applicant does not hold ("... | MSc Computer Engineering", Sécheron's
        # Workable headline from an earlier pass) stayed because it was filled.
        if field.kind in {"text", "textarea", ""} and len(str(field.value or "").strip()) >= 12:
            try:
                from ..ai.prose_truth import untrue_prose
                if untrue_prose(str(field.value), str(field.label or ""), None).startswith("invented_degree"):
                    print(f"      [PREFILL] kayda aykırı derece: {str(field.label or '')[:50]}")
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "prefill.prose_truth")
        # A POSTAL CODE WITHOUT A DIGIT IS A CITY. Atlas Copco's stored
        # SuccessFactors profile held "Istanbul" in "ZIP / City Code"; read as
        # answered, it would have gone out instead of 34000 (2026-11-25).
        if field.kind in {"text", ""} and self._semantic_profile_kind(field) == "postal_code":
            wanted = str(self._deterministic_profile_answer(field) or "")
            shown = str(field.value or "").strip()
            if shown and re.search(r"\d", wanted) and not re.search(r"\d", shown):
                return True
            # Someone else's code from an earlier draft is not his either.
            own = re.sub(r"\W", "", wanted or str(dict((getattr(self, "profile_data", None) or {}).get("personal") or {}).get("postal_code") or "")).casefold()
            if shown and re.search(r"\d", own) and own not in re.sub(r"\W", "", shown).casefold():
                return True
        # AN IDENTITY FACT IN A QUESTION'S BOX IS NOT ITS ANSWER. EOS (Greenhouse):
        # "Do you require any reasonable adjustments ...? If so, please state
        # below." held "Istanbul" -- the City autocomplete's text landed in it
        # -- read as answered and was sent (2026-11-06).
        if field.kind in {"text", "textarea", ""} and str(field.value or "").strip() \
                and not self._semantic_profile_kind(field):
            personal = dict((getattr(self, "profile_data", None) or {}).get("personal") or {})
            facts = {normalize_text(str(personal.get(k) or "")) for k in (
                "city", "district", "street_address", "street_name", "first_name", "last_name",
                "full_name", "email", "phone", "postal_code", "country")} - {""}
            label_n = normalize_text(str(field.label or ""))
            shown = normalize_text(str(field.value or ""))
            if shown in facts and ("?" in str(field.label or "") or len(label_n.split()) >= 5) \
                    and shown not in label_n and not re.search(
                        r"\b(city|town|location|located|live|living|reside|address|based|where|name|e ?mail|phone|"
                        r"contact|country|postal|zip|district|stadt|ort|wohnort|sehir|ilce)\b",
                        label_n):
                print(f"      [PREFILL] kimlik bilgisi soru kutusunda: {str(field.label or '')[:60]} = {field.value!r}")
                return True
        # A NUMBER THAT REPEATS ITS DIAL CODE IS WRONG. Rippling's CV parser
        # wrote "905301234566" beside a picker already showing "+90 TR"
        # (+90 90 537...); read as answered, it would have been sent.
        # A dial box ("Türkiye (+90)", Workday phoneNumber--countryPhoneCode)
        # is not the subscriber number: correcting it typed 5301234566 into it.
        dial_box = bool(
            re.search(r"[A-Za-zÀ-ž]{3,}", str(field.value or ""))
            or re.search(r"countryphonecode|phonecountrycode|dialcode|phone_?code|extension",
                         str(getattr(field, "dom_id", "") or ""), re.I)
        )
        if field.kind == "tel" and str(field.value or "").strip() and not dial_box:
            try:
                target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                if target.count() and self._phone_country_verified_near_target(target):
                    wanted = str(self._deterministic_profile_answer(field) or "")
                    if wanted and not self._phone_value_matches_expected(
                        str(field.value or ""), wanted, allow_local=True,
                    ):
                        return True
                    digits = re.sub(r"\D", "", str(field.value or ""))
                    if applicant.is_international(digits) and not str(field.value).lstrip().startswith("+"):
                        return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_should_correct_prefilled.tel")
        # A HISTORY ROW IS THE RECORD'S, WHOEVER FILLED IT. A CV parser (or a
        # draft the site restored) leaves "Anadolu University | 2020 - 2025"
        # in School, a date in Field of Study, a job in an education row.
        # Filled read as answered, so nothing was ever corrected. The row's
        # record decides: a differing box is rewritten, a surplus row goes
        # back to the writer (which deletes it).
        # Lists too (a parsed row's "United States" under a Türkiye record):
        # the observe-only read never opens or types into a list.
        # A box over the page's written limit is wrong as it stands.
        if field.kind in {"text", "textarea"} and str(field.value or ""):
            limit = self._written_length_limit(field)
            if limit and len(str(field.value or "")) > limit:
                return True
        if field.kind not in {"radio", "checkbox"}:
            try:
                row_answer = self._repeat_row_answer(field, observe_only=True)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_should_correct_prefilled.row")
                row_answer = None
            if row_answer is not None:
                verdict, wanted_row = row_answer
                if verdict == "surplus":
                    return True
                if verdict == "answer" and wanted_row:
                    # THE CV'S OWN WORDS ARE THE RECORD'S DESCRIPTION. Breezy's
                    # parser fills each row's Summary with the CV bullets; it
                    # was erased and replaced by the profile's one-line
                    # summary -- slower, and a shorter account of the job.
                    # Names and dates are still corrected; prose is kept.
                    shown = str(field.value or "").strip()
                    if (
                        self._repeat_field_role("work_experience", field) == "description"
                        and len(shown) >= 40
                        and len(re.findall(r"[^\W\d_]", shown)) >= 30
                    ):
                        # ...but only prose ABOUT this job. Noesis' three rows
                        # held a model's motivation letter ("a oportunidade na
                        # Noesis..."), kept as "the CV's own words".
                        record_words = {w for w in normalize_text(str(wanted_row)).split() if len(w) >= 5}
                        shown_words = set(normalize_text(shown).split())
                        if not record_words or len(record_words & shown_words) >= max(2, 0.4 * len(record_words)):
                            return False
                        return True
                    # A NAME BOX HOLDS THE NAME. "Anadolu University | 2020 -
                    # 2025" contains the school, so it read as matching and the
                    # parser's dates went to the employer inside School.
                    if field.kind in {"text", "textarea"} and self._repeat_field_role(
                        "work_experience" if self._repeat_field_role("work_experience", field)
                        in {"company", "job_title"} else "education", field,
                    ) in {"company", "job_title", "school", "major"}:
                        return normalize_text(shown) != normalize_text(str(wanted_row))
                    return not self._value_matches_expected(
                        field, str(field.value or ""), str(wanted_row)
                    )
                return False
        # A foreign country inherited from a draft is corrected (emptied).
        from .answer_selection import foreign_country_prefill
        if foreign_country_prefill(field):
            return True
        # THE SITE'S HOME COUNTRY IS NOT THE APPLICANT'S. BWI's "Land" ships
        # "Deutschland" selected with "Türkei" in the list; read as answered,
        # a German address was sent for an applicant in Istanbul.
        try:
            from ..country_names import is_home_country
            from .answer_selection import _COUNTRY_FACT_INTENTS
            if (
                field.kind in {"select", "combobox"} and field.options
                and str(field.value or "").strip()
                and not is_home_country(str(field.value))
                and any(is_home_country(str(o)) for o in field.options)
                and classify_intent(field.label, field.context_text, kind=field.kind,
                                    options=list(field.options or [])) in {"RESIDENCE_COUNTRY"}
            ):
                return True
            # ...nor when the picker has not loaded its rows yet (ADP).
            if (
                field.kind == "combobox" and not field.options
                and re.fullmatch(
                    r"(?i)\s*(?:united states(?: of america)?|usa?|canada|australia|united kingdom|great britain|uk|"
                    r"ireland|germany|deutschland|france|netherlands|belgium|austria|switzerland)\s*", str(field.value or ""))
                and re.fullmatch(r"(?i)\W*(?:home |residence )?country(?: of residence|/region)?\W*", str(field.label or ""))
            ):
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_should_correct_prefilled.home_country")
        # THE SITE'S TEMPLATE IS NOT THE APPLICANT'S ANSWER. jobposting.pro
        # ships "Describe your motivations" holding "Madam, Sir, I propose my
        # application for the job ..." as the box's own default text.
        if field.kind == "textarea" and len(str(field.value or "").strip()) >= 40:
            try:
                if self.field_locator(field.key).evaluate(
                    "el => el.value === el.defaultValue && !!el.defaultValue.trim()"
                ):
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_should_correct_prefilled.template")
        # A LEVEL THE WIDGET MOUNTED WITH IS NOT A LEVEL ANYONE CHOSE.
        # PeopleForce's language row arrives on its first rung, "Beginner
        # (A1)"; read as answered, a C1 English went in as A1.
        if (
            field.options
            and self._is_language_proficiency_field(field)
            and normalize_text(str(field.value or "")) == normalize_text(field.options[0])
        ):
            return True
        # A CLOSED QUESTION THE RECORD ANSWERS IS NEVER INHERITED: Reboot
        # Monkey's "Do you have Linux experience?" arrived on No and was sent
        # as answered (ai/answer_truth).
        if field.options and str(field.value or "").strip():
            try:
                from ..ai.answer_truth import contradiction
                if contradiction(str(field.label or ""), [str(o) for o in field.options],
                                 str(field.value or ""), dict(self.profile_data or {})):
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_should_correct_prefilled.record_truth")
            # "Previously applied to Amazon?" kept the profile's old "No"
            # after a dozen AWS applications; the ledger decides.
            if re.search(r"(?i)\b(?:previously|ever|already|before)\b.{0,20}\bappl(?:ied|y)\b", str(field.label or "")) \
                    and normalize_text(str(field.value or "")).startswith("no"):
                return True
        if str(field.value or "").strip() and re.search(
            r"(?i)\bdate of (?:your |the )?(?:previous |prior |last )?application\b", str(field.label or "")
        ):
            from .answer_selection import _first_application_date
            first = _first_application_date(
                str(getattr(self.job, "company", "") or ""), str(getattr(self.job, "job_id", "") or ""),
            )
            if first and not str(field.value).strip().startswith(first[:7]):
                return True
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
            # A German portal mounts "Kommunikationssprache" on Deutsch. That
            # default says the applicant corresponds in German; the record
            # says A2.
            "NOTIFICATION_LANGUAGE",
            # LEGAL STATEMENTS ARE NEVER INHERITED. Workday keeps a draft
            # server-side, so a wrong answer from an earlier session comes back
            # already selected: "Have you previously worked at Flex?" was
            # answered Yes by a model in one run and arrived pre-selected in
            # the next, where `answered=true` meant nothing re-examined it.
            # These four say something about the applicant to an employer, so
            # a value that contradicts the policy is corrected, not inherited.
            "WORK_AUTHORIZATION", "VISA_SPONSORSHIP", "CITIZENSHIP_REQUIREMENT",
            "FORMER_EMPLOYEE", "FORMER_EMPLOYEE_DETAIL",
            "CURRENT_TARGET_EMPLOYEE",
            # Lever's CV parser fills "Current company" with the LAST
            # employer; the record says the applicant is not employed now. Whether the
            # engine corrected it depended on whether the parser finished
            # before the cursor arrived.
            "CURRENT_COMPANY",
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
        # A DIAL PICKER THAT MOUNTED ON THE SITE'S OWN COUNTRY IS NOT AN
        # ANSWER. Rippling ships its phone widget showing "+1 US", which made
        # the control count as answered: the engine typed the Turkish number
        # beside an American dial code and the form was wrong before it was
        # even finished.
        if field.kind in {"select", "combobox"} and self._is_phone_dial_field(field):
            from .phone import dial_code_digits

            wanted = dial_code_digits(
                str((dict(self.profile_data or {}).get("personal") or {}).get(
                    "phone_country_code"
                ) or "")
            )
            shown = dial_code_digits(str(field.value or ""))
            if wanted and shown and wanted != shown:
                return True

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
            from ..utils import canonical_country_option
            expected_country = canonical_country_option(str(expected))
            current_country = canonical_country_option(current)
            if expected_country:
                return current_country != expected_country

        return normalize_text(current) != normalize_text(str(expected))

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
            from ..ai.form_agent_v2 import (
                _explicit_sensitive_answer,
                _stated_spellings,
                ethnic_origin_option,
            )
            from ..ai.form_agent_v2 import find_option as _agent_find_option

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

    def _own_document_names(self, expected_answer: str | None) -> list[str]:
        """The files this engine would send, so a slot can be asked if it has one.

        The documents-first pass attaches the CV before the ordered loop ever
        reaches the slot, so at that point there is no expected answer to
        compare against -- and AFAS InSite, which empties input.files, was
        handed the same CV a second time.
        """
        names: list[str] = []
        if expected_answer:
            names.append(str(expected_answer))
        files = getattr(self, "files", None)
        for attribute in ("resume", "cover_letter_file", "photo_file"):
            value = getattr(files, attribute, None)
            if value:
                names.append(str(value))
        seen: list[str] = []
        for name in names:
            if name not in seen:
                seen.append(name)
        return seen

    def _upload_widget_shows_file(self, field: DetectedField, expected: str) -> bool:
        """Does this upload control's own block display the file we sent it?

        The name must be the document's own, and the search stops at a block
        that owns a second file input -- otherwise a CV attached to the slot
        above would answer for an empty cover-letter slot beside it.
        """
        import os

        stem = normalize_text(os.path.splitext(os.path.basename(str(expected)))[0])
        if len(stem) < 5:
            return False
        # Asked 150 times in one Effectory fill (1.7 s): every answered-check
        # of every file field re-read the same unchanged block. One answer per
        # DOM generation.
        signature = getattr(self, "_last_dom_signature", None)
        memo = getattr(self, "_upload_shows_memo", None)
        if not isinstance(memo, dict) or memo.get("_sig") != signature or signature is None:
            memo = {"_sig": signature}
            self._upload_shows_memo = memo
        memo_key = (str(field.key or ""), stem)
        # A shown file stays shown for the generation; "not shown" is kept for
        # two seconds only -- an upload in between must be seen at once.
        cached = memo.get(memo_key) if signature is not None else None
        if cached is not None and (cached[0] or __import__("time").monotonic() - cached[1] < 2.0):
            return cached[0]
        result = self._upload_widget_shows_file_uncached(field, stem)
        if signature is not None:
            memo[memo_key] = (result, __import__("time").monotonic())
        return result

    def _upload_widget_shows_file_uncached(self, field: DetectedField, stem: str) -> bool:
        try:
            shown = self._scope.locator(
                f'[data-eaa-field="{field.key}"]'
            ).first.evaluate(
                r"""
                (el) => {
                  const NS = window.__EAA;
                  const deep = node => (NS && NS.deepTextOf)
                    ? NS.deepTextOf(node, 900)
                    : String(node.innerText || node.textContent || '');
                  const files = node => (NS && NS.deepQueryWithin)
                    ? NS.deepQueryWithin(node, 'input[type="file"]').length
                    : node.querySelectorAll('input[type="file"]').length;
                  let node = el.parentElement, text = '';
                  for (let depth = 0; node && depth < 5; depth++) {
                    if (files(node) > 1) break;
                    text = deep(node);
                    const root = node.getRootNode && node.getRootNode();
                    node = node.parentElement
                      || ((root && root.nodeType === 11) ? root.host : null);
                  }
                  return text;
                }
                """
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_upload_widget_shows_file")
            return False
        return stem in normalize_text(str(shown or ""))

    def _field_effectively_answered(
        self,
        field: DetectedField,
        *,
        expected_answer: str | None = None,
    ) -> bool:
        """Verify accepted values semantically, not merely by non-empty state."""
        current = str(field.value or "").strip()

        # A WIDGET THAT MOVED THE FILE OUT OF THE INPUT STILL SHOWS IT.
        #
        # AFAS InSite (werkenbijneelevat.nl) clears input.files once it has
        # taken the upload and draws an attachment row instead, so the slot
        # read back empty on every pass and the CV was attached THREE times to
        # one application. Same rule as the dial control below: what the page
        # shows is the answer -- but only this exact file, never a ".pdf" in a
        # hint, so a slot that really is empty still gets its document.
        if field.kind == "file" and not current:
            for candidate in self._own_document_names(expected_answer):
                if self._upload_widget_shows_file(field, candidate):
                    return True

        # A language list holding fewer languages than the record is not done.
        if self._multi_select_short_of_record(field):
            return False

        # A decline the applicant never chose is not an answer. Guarded by an
        # expected value: once the engine has written a decline ON PURPOSE, the
        # receipt comparison owns the field and this cannot re-open it.
        if expected_answer is None and self._demographic_decline_is_only_the_default(field):
            return False

        # THE OPTION THE BROWSER PICKED IS NOT AN ANSWER EITHER.
        #
        # A required native <select> still on its first option is a question
        # nobody has answered; the page simply loads that way. Supportwave's
        # Skills Matrix asks four "years of experience" questions through
        # selects whose first option is "0", and all four read back answered
        # before the engine had looked at them.
        #
        # Same guard as the decline above: once the engine has written this
        # control on purpose -- even if the answer IS the first option -- the
        # receipt comparison owns it and this cannot re-open it.
        # A radio the page's HTML ships checked is the same thing: between.tech
        # pre-ticks "Yes" on "¿Dispones de certificado de discapacidad...?",
        # and the applicant would have declared a disability the applicant never stated.
        if (
            expected_answer is None
            and field.required
            and field.kind in {"select", "radio"}
            and field.default_selection
        ):
            return False

        # A required structural dial-code is complete when 90/+90/Türkiye is
        # selected, regardless of the widget's display formatting.
        if self._is_phone_dial_field_runtime(field):
            if not current:
                # A PICKER THAT SHOWS ITS ANSWER WITHOUT STORING ONE.
                #
                # Greenhouse's Country control renders a flag and "+90" and
                # exposes no value at all, so this said "unanswered" about a
                # control that was already right. The engine then tried to
                # select the country it was already on, React replaced the
                # control mid-write, and the run ended with "Alanın kimliği
                # değişti ve yeniden bulunamadı" -- on a form where every
                # other field had been filled correctly.
                #
                # What the page shows is the answer. This is the same live
                # check the writer and the verifier already use.
                return self._dial_control_shows_home(field)
            digits = self._phone_digits(current)
            if (digits and digits == applicant.dial()) or applicant.phone_country().named_in(current):
                return bool(field.valid)
            if expected_answer:
                wanted_digits = self._phone_digits(expected_answer)
                if wanted_digits and digits == wanted_digits:
                    return bool(field.valid)
            # A NATIVE SELECT STORES A CODE AND SHOWS A COUNTRY.
            #
            # Greenhouse's picker holds "TR" in .value while its chosen option
            # reads "Turkey +90". Comparing the stored value alone rejected a
            # selection that had just been made correctly, the field was tried
            # twice more and the run stopped with "Telefon ülke/alan kodu
            # seçilemedi" -- on a control already set to Türkiye.
            return self._dial_control_shows_home(field)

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
            # THE ENGINE'S OWN LOCAL NUMBER IS ITS ANSWER. It writes a bare
            # national number only after it placed the dial beside it; the
            # neighbour check could not see Notino's select2 "TR (+90)" and the
            # filled phone blocked Submit as unanswered.
            if (
                expected_answer
                and not str(expected_answer).lstrip().startswith("+")
                and self._phone_digits(current) == self._phone_digits(str(expected_answer))
                and bool(field.valid)
            ):
                return True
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
                return applicant.starts_with_dial(current) and bool(field.valid)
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
            if str(field.error or "").strip():
                return False
            # A bare aria-invalid over a written paragraph is ADP's load-time
            # flag (every question carries it, its error label empty); the
            # free-text rescue's answer stalled JHFOSTER as "unanswered".
            if not field.valid and not (field.kind == "textarea" and len(current) >= 20):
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
        current_norm = normalize_text(current)
        expected_norm = normalize_text(str(expected_answer))
        if current_norm == expected_norm:
            return True

        # A LOCATION SEARCH ANSWERS WITH THE PLACE IT RESOLVED TO.
        #
        # SmartRecruiters' City box was asked for "Istanbul" and committed
        # "Istanbul, Türkiye" -- its own qualified name for the place that was
        # asked for. Compared as plain text that read as drift, so a finished
        # form was held at the coverage gate with City named as unanswered and
        # Next was never pressed. The expansion is only accepted when the
        # site's value BEGINS with what was asked for and then qualifies it;
        # a different city cannot pass, because a different city does not
        # start with this one.
        if (
            field.kind in {"combobox", "select", "text"}
            and expected_norm
            and current_norm.startswith(expected_norm)
            and current_norm[len(expected_norm):].lstrip().startswith((",", "-", "/", "("))
        ):
            return True
        return False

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
        # THE OPERATOR'S OWN FILL IS NOT A CANDIDATE FOR PROCESSING.
        # A field the human completed during a manual pause is finished work;
        # re-verifying it is how a takeover turned into a fight over the same
        # control and the form stopped moving forward. Released only when the
        # control goes blank again (_manual_lock_active).
        try:
            if self._manual_lock_active(field):
                return False
        except Exception:  # noqa: BLE001 - a lock must never block the pass
            pass

        # AN OPTIONAL "LANGUAGE VARIANTS" BOX IS LEFT AS IT IS. SuccessFactors
        # (Government of Alberta): the empty optional sub-list under each
        # language row got "English||German" from the model, no row matched,
        # and the add loop ran until the loop breaker (2026-12-21).
        if not field.required and re.search(r"(?i)\bvariants?\b", str(field.label or "")):
            return False

        # REFUSED FOR ITS LENGTH OUTRANKS EVERY "ALREADY DONE" BELOW. Taleo said
        # "Job Title exceeds the maximum length allowed (25)" at the top of the
        # page; our own words still stood in the box, read as finished, and
        # Save was pressed four times (Scripps, 2026-12-25).
        if self._refused_as_too_long(field):
            return True

        # A same-session receipt is only an expected value, never acceptance
        # proof. Re-check every completed operation against the exact live
        # control. This also prevents a stale extractor snapshot from refilling
        # an already-correct phone/contact input on every cursor iteration.
        previous = getattr(self, "_completed_operations", {}).get(
            self._operation_key(field)
        )
        if previous is not None:
            # THIS PASS HAS ALREADY LOOKED. The ordered loop hands in fields
            # it extracted moments ago, and the extraction signature digests
            # every control's live value -- so for a typed-in box (and an
            # upload whose name the same extraction found on the page) the
            # observation IS the live check. Re-asking the browser for every
            # finished field on every iteration made verification grow with
            # the square of the form: ~480 round trips per answered field on a
            # 22-field form (counted live). Anything that does not match still
            # gets the exact live verification below.
            if not str(field.error or "").strip() and field.valid:
                if field.kind in self._TEXT_LIKE_KINDS and self._value_matches_expected(
                    field, str(field.value or ""), str(previous)
                ):
                    return False
                # A list whose chosen row IS the answer, the same way: medmix's
                # 100 finished skill rows were asked again before every next
                # one, 5 s a turn (2026-12-12). Equality only.
                if field.kind == "select" and not getattr(field, "multiple", False) \
                        and normalize_text(str(field.value or "")) \
                        and normalize_text(str(field.value or "")) == normalize_text(str(previous)):
                    return False
                if field.kind == "file" and str(field.value or "").strip() and (
                    Path(str(field.value)).name.casefold() == Path(str(previous)).name.casefold()
                ):
                    return False
            # THE SAME READING HAS THE SAME VERDICT. "+90 5.." under a receipt
            # of "5..", or a list painting its row another way, was asked live
            # again for every later answer (28 s of one form, 2026-12-25). An
            # empty reading says nothing and is always asked.
            shown = str(field.value or "").strip()
            clean = bool(shown) and field.valid and not str(field.error or "").strip()
            verdicts = self.__dict__.setdefault("_accepted_readings", {})
            op_key = self._operation_key(field)
            if clean and verdicts.get(op_key) == (shown, str(previous)):
                return False
            try:
                accepted = self._operation_already_accepted(field, previous)
            except Exception:
                return True
            if accepted and clean:
                verdicts[op_key] = (shown, str(previous))
            else:
                verdicts.pop(op_key, None)
            return not accepted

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
        # AN UNTICKED TERMS AGREEMENT IS NOT AN ANSWERED "NO". Raise: the
        # optional-looking "I agree to the Terms of Service & Privacy Policy"
        # read as answered while unchecked, and Apply stayed disabled
        # (2026-12-21). Marketing/SMS/newsletter boxes are not agreements.
        if field.kind == "checkbox" and str(field.value or "").strip().casefold() in {"", "no", "false"}:
            said = normalize_text(str(field.label or ""))
            if re.search(r"\bi (?:agree|accept|consent|have read)\b.{0,40}\b(?:terms|privacy|conditions|data protection)\b", said) \
                    and not re.search(r"\b(?:sms|marketing|newsletter|promotion|offers|updates|text messages|automated voice)\b", said):
                return True
        return not answered

    @staticmethod
    def _single_choice_field(field: DetectedField) -> bool:
        if getattr(field, "multiple", False):
            return False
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

    @staticmethod
    def _optional_field_worth_ai(field: DetectedField) -> bool:
        """Resolve optional questions only when an answer is professionally useful."""
        if field.required:
            return True
        label = normalize_text(field.label)
        # Never infer optional identity/honorific facts.  This is the root cause
        # of fields such as Oracle Title being guessed as "Doctor".
        if any(token in label for token in (
            "title", "titel", "titre", "titolo", "titulo",
            "honorific", "salutation", "middle name", "preferred name",
            "maiden name", "former name"
        )):
            return False
        if bool(field.options) and field.kind in {
            "select", "radio", "checkbox_group", "combobox"
        }:
            return True
        return field.kind == "textarea"

    def _stance_or_open_question(self, field: DetectedField) -> bool:
        """Can a second model turn still answer this, or is a fact missing?

        The full-form planner returns ``manual_required`` for two very
        different situations, and the engine used to stop for both. One is a
        genuinely missing record - a licence number, an employment row - where
        stopping is right. The other is a question nobody can look up: "would
        you be okay jumping on a call?", "anything else we should know?". The
        applicant answered those the day the applicant wrote their profile, and the
        field-scoped model reads that stance with the full CV in context, so it
        gets its turn before the run stops on a finished form.
        """
        if self._semantic_profile_kind(field):
            return False
        if str(field.kind or "").casefold() not in {"text", "textarea", "contenteditable"}:
            return False
        intent = classify_intent(
            field.label, field.context_text, kind=field.kind,
            options=list(field.options or []),
        )
        if intent == "WORK_STANCE":
            return True
        # A BOX THAT ASKS FOR AN EXPLANATION IS NOT A MISSING RECORD.
        #
        # "... authorized to work there? (If you require visa sponsorship now
        # or in the future, please provide a brief explanation.)" classifies
        # as a legal question, and the legal facts behind it are in the
        # profile - what the planner cannot do is write the paragraph. The
        # field model reads the same evidence with the whole CV and writes it;
        # stopping the run here would be a manual checkpoint for a question
        # the applicant has already answered.
        if asks_for_detail(f"{field.label} {field.context_text[:200]}"):
            return True
        return (
            intent in {"UNKNOWN", "ADDITIONAL_INFORMATION"}
            and len(str(field.label or "").strip()) >= 12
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
                    const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`);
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
        # One list, in constants.py. This method used to carry its own copy and
        # the two had drifted apart.
        markers = FormEngineConstants.COVER_LETTER_MARKERS
        if any(marker in own for marker in markers):
            return True
        if own not in {"application free text question", "application question", ""}:
            return False
        context = normalize_text(field.context_text[:700])
        return any(marker in context for marker in markers)

    @staticmethod
    def _is_cover_letter_question(field: DetectedField) -> bool:
        """A cover-letter-family box that does not NAME a letter slot.

        The letter goes only where the box calls itself a letter or a message
        ("Cover letter", "Message to the Hiring Team", "Anschreiben"). Any
        other box in the family asks its own question -- "tell us why you are
        the best fit", "why are you interested" -- and the model answers it
        (prose_box_brief) instead of the letter being pasted in a second time.
        """
        if not AnswerSelectionMixin._is_cover_letter_field(field):
            return False
        own = normalize_text(field.label)
        if own in {"application free text question", "application question", ""}:
            own = normalize_text(field.context_text[:700])
        questions = FormEngineConstants.COVER_LETTER_QUESTION_MARKERS
        letters = [m for m in FormEngineConstants.COVER_LETTER_MARKERS if m not in questions]
        return not any(marker in own for marker in letters)

    @classmethod
    def _looks_like_phone_type_options(cls, options) -> bool:
        """True when a list offers device types rather than numbers."""
        values = [normalize_text(str(option)) for option in list(options or [])]
        values = [v for v in values if v and not cls._PLACEHOLDER_RX.match(v)]
        if not values:
            return False
        # Workday (Alfa): "Personal Landline" / "Personal Mobile/Cell" -- a
        # device word with an owner word around it is still a device type.
        def device(value: str) -> bool:
            if value in cls._PHONE_TYPE_WORDS:
                return True
            words = set(w for w in re.split(r"[^\w]+", value) if w)
            # NVIDIA (Workday): "Home" / "Home Cellular".
            if bool(words & {"mobile", "cell", "cellular", "landline", "telephone", "voip", "fax", "pager", "mobil", "festnetz"}) \
                    and len(words) <= 4:
                return True
            # BMO (Workday): "Business Primary / Personal Secondary" -- owner
            # and rank words only, no device word, still a phone TYPE.
            return bool(words) and len(words) <= 3 and words <= {
                "business", "personal", "home", "work", "office", "private", "primary",
                "secondary", "main", "other", "daytime", "evening", "alternate",
            }
        hits = sum(1 for v in values if device(v))
        # Murex (Workday): the list offered "Mobile" alone; 5301234566 was
        # looked for in it and the job stopped as INCOMPLETE.
        if len(values) == 1:
            return hits == 1
        return hits >= 2 and hits >= (len(values) + 1) // 2

    @staticmethod
    def _semantic_profile_kind(field: DetectedField) -> str:
        """Profile firewall, with the control's own shape as the last word."""
        # A LONE TICK BOX IS NO ADDRESS LINE: "By clicking here, I STATE that I
        # have read..." was the State box and got "Istanbul" (Centric, 2026-12-12).
        if str(field.kind or "") in {"file", "checkbox"}:
            return ""
        semantic = AnswerSelectionMixin._semantic_profile_kind_by_label(field)
        if not semantic:
            return ""
        # A QUESTION THAT NAMES A PLACE IS NOT A PLACE BOX. "Are you legally
        # authorized to work in the country/region of the job...?" read
        # "region" and was answered "Istanbul" (Miniclip).
        label_raw = str(field.label or "").strip()
        if semantic in {"city", "state", "street_address", "postal_code", "country"} and (
            "?" in label_raw or re.match(
                r"(?i)^\W*(are|do|does|have|has|can|will|would|is|did)\b", label_raw
            )
        ):
            return ""
        # The employer's phone is not the applicant's phone.
        if semantic in {
            "phone", "email", "website", "linkedin_url", "street_address", "city",
            "state", "postal_code", "full_name", "full_name_last_first", "first_name", "last_name",
        } and FormEngineConstants._OTHER_OWNER_RX.search(normalize_text(str(field.label or ""))):
            return ""
        kind = str(getattr(field, "kind", "") or "").casefold()
        # A paragraph over a pick-list is a question too: Fielmann's consent
        # dropdown ends "... by post or email" and was offered the address.
        if (
            (kind in {"checkbox", "checkbox_group", "radio"}
             or (kind in {"select", "combobox"} and (re.match(
                 r"\s*(?:would|do|does|are|is|have|has|can|will)\b", str(field.label or ""), re.I
             ) or len(str(field.label or "")) > 80)))
            and semantic in FormEngineConstants._TEXT_ONLY_PROFILE_FACTS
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
        # A free-text "Title" under a work-experience heading is the JOB title
        # (SuccessFactors: "Work Experience (Please enter your current/most
        # recent employer)" > Title, Employer). It was answered "Mr".
        if semantic == "honorific" and not options and re.search(
            r"\b(work experience|employment|employer|current job|job title|position|occupation|"
            r"berufserfahrung|arbeitgeber|exp[eé]rience professionnelle|esperienza lavorativa|"
            r"experiencia laboral|werkervaring|i[sş] deneyimi)\b",
            normalize_text(str(getattr(field, "context_text", "") or "")),
        ):
            return ""
        return semantic

    @staticmethod
    def _semantic_profile_kind_by_label(field: DetectedField) -> str:
        """High-confidence semantic firewall for boring profile fields.

        These fields must never receive an LLM-generated paragraph or a stale
        learned answer.  The classifier deliberately prefers input type and the
        field's own label over broad surrounding section text.
        """
        german_name = german_profile_name_kind(field.label)
        if german_name:
            return german_name
        label = normalize_text(field.label)
        context = normalize_text(field.context_text[:260])
        hint = f"{label} {context}".strip()
        own_intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        # A QUESTION THE FIELD ASKS OUTRANKS A WORD IT CONTAINS. Rippling's
        # "What is your desired salary range (in the currency applicable to
        # your region)?" carries the word "region", so the address firewall
        # claimed it and wrote "Istanbul" into the salary box. The control
        # shape used to gate this (number/stepper); the question is the reason.
        if own_intent in {
            "START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS",
            "SALARY_EXPECTATION", "EXPERIENCE_YEARS", "NOTICE_PERIOD",
        }:
            # A counter/rate/quantity control is never a contact phone field,
            # even when a reused React input carries stale tel/name metadata.
            return ""
        # WHAT A REPEATABLE EMPLOYMENT CARD CALLS ITSELF.
        #
        # One definition, shared with the intent classifier: two matchers that
        # disagree about where an employment card begins is how a bare "Title"
        # beside Company / Office location / From / To fell through to the
        # honorific rule and the applicant's SALUTATION was written into the
        # job-title box -- observed live on SmartRecruiters, with "Title is
        # required" still showing underneath it.
        history_owned = employment_card_context(field.context_text) and not (
            label in {"phone", "phone number", "telephone"} and applicant_contact_block(field.context_text))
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
        # THE EXTENSION AND THE DIAL BOX ARE PARTS, NOT THE NUMBER. Workday
        # (Nadara) labels device type, country code, number and extension all
        # "Phone Number"; the number was written into "phoneNumber--extension",
        # refused, and the run looped. The control's own id says which part.
        own_id = str(getattr(field, "dom_id", "") or "").casefold()
        if re.search(r"extension|\bext\b|durchwahl|dahili", own_id) or re.search(
            r"(^|\b)(extension|ext|durchwahl|dahili)(\b|$)", label
        ) or (
            field.kind == "tel" and re.search(r"countryphonecode|phonecode|dialcode|country_code|countrycode", own_id)
        ):
            return ""
        # A FREE-TEXT "AREA CODE" IS THE NUMBER'S FIRST DIGITS. SF Alberta
        # "* Area Code (Eg. XXX):" beside the phone box went to the model and
        # got the postal code 34000 (2026-12-21). A list is the dial code.
        if field.kind in {"text", "tel", "number"} and not (field.options or []) and re.search(
            r"(^|\b)(area code|alan kodu)(\b|$)", label
        ) and not re.search(
            # "Phone Number ... Please input WITH area code": the whole number
            # (Scripps' Taleo got "537", 2026-12-25).
            r"\b(?:with|w|incl\w*|plus|and) (?:the |your |an )?area code\b|\b(?:phone|mobile|cell\w*|telephone) number\b.*\barea code\b"
            r"|\balan kodu(?:yla| ile| dahil)\b", label
        ):
            return "phone_area_code"
        # A BARE "Type" OVER Mobile / Home / Work / Other IS THE PHONE'S: the
        # model answered "Work" for a private mobile (ClearCompany, 2026-12-27).
        if label == "type" and any("mobile" in normalize_text(str(o)) or "cell" in normalize_text(str(o)) for o in field.options or []) \
                and AnswerSelectionMixin._looks_like_phone_type_options([o for o in field.options if normalize_text(str(o)) != "other"]):
            return "phone_type"
        if field.kind == "tel" or re.search(
            r"(^|\b)(phone|phone number|telephone|mobile|gsm"
            r"|telefon\w*|cep telefonu|cep no|cep numarasi)(\b|$)", label
        ):
            # Same label, different question: a device-type picker beside the
            # number box. Its options say which one this is.
            if label in {"phone type", "phone device type", "type of phone", "mobile type"} or AnswerSelectionMixin._looks_like_phone_type_options(getattr(field, "options", None)):
                return "phone_type"
            return "phone"
        if "linkedin" in label and any(x in label for x in ("url", "profile", "link", "linkedin")):
            return "linkedin_url"
        if field.kind == "url" and "linkedin" in hint:
            return "linkedin_url"
        if re.search(r"\b(website|portfolio|homepage)\b", label) and field.kind in {"text", "url"}:
            return "website"
        # ANOTHER NETWORK'S PROFILE IS NOT A FREE-TEXT QUESTION.
        #
        # SmartRecruiters asks for LinkedIn, Facebook, X (fka Twitter) and a
        # website side by side. Only LinkedIn and Website were known here, so
        # the other two reached the model -- which answered X with the
        # applicant's LinkedIn URL, and the page refused it: "Please enter a
        # valid X (fka Twitter) identifier". A handle is a record: the profile
        # has it, or the field is left alone.
        if field.kind in {"text", "url"} and (
            re.search(
                r"\b(twitter|facebook|instagram|github|gitlab|xing|stack ?overflow"
                r"|behance|dribbble|tiktok|youtube)\b",
                label,
            )
            or label in {"x", "x url", "x profile", "x handle"}
        ) and not (
            # "Have you built CI/CD pipelines? ... (e.g., Jenkins, GitHub Actions)" got the
            # GitHub link (fullthrottle.ai, 2026-12-28): a product in a question about work.
            re.search(r"\bgit(?:hub|lab) (?:actions?|ci|runners?|workflows?|copilot|enterprise|pipelines?)\b", label)
            or (len(label) > 60 and not re.search(
                r"\b(?:url|links?|profiles?|handles?|username|account|share|provide|repo\w*|portfolio)\b", label))
        ):
            return "social_profile"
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
        # ONE WORD OR TWO IS THE SAME QUESTION.
        #
        # This matched "birth date" and missed "Birthdate". Swedbank writes it
        # closed up, so the applicant's own recorded birth date was never
        # offered: the field went to the model, which answered it correctly and
        # was refused for drifting off a locked intent, and a run spent six
        # providers on 15.01.2000.
        if re.search(
            r"(^|\b)(date of birth|birth ?date|birthday|birth day|dob"
            r"|date of birth dd mm yyyy"
            r"|dogum ?tarihi|do\u011fum ?tarihi|geburtsdatum|geburtstag"
            r"|geboortedatum|data di nascita|date de naissance"
            r"|fecha de nacimiento|data de nascimento"
            r"|f(?:o|\u00f6)delsedatum|f(?:o|\u00f8)dselsdato|syntym(?:a|\u00e4)aika)(\b|$)",
            label,
        ):
            return "date_of_birth"

        # A BOX THAT SPELLS OUT "Last Name, First Name" wants both, in that
        # order. Hill (Oracle) got the first name alone (2026-12-21).
        if re.search(r"(^|\b)(?:last name|surname|family name)\s*,?\s*(?:preferred )?(?:first name|given name)(\b|$)", label):
            return "full_name_last_first"
        # ONE BOX THAT ASKS FOR BOTH IS THE FULL NAME. Ashby's "First and Last
        # name." matched "last name" and got "Sample" alone.
        if re.search(
            r"(^|\b)(first (?:and|&|/) last name|first name (?:and|&|/) (?:last name|surname)"
            r"|name (?:and|&|/) surname|first (?:and|&) family name|vor ?und nachname"
            r"|nome e cognome|nom et prenom|prenom et nom|nombre y apellidos?)(\b|$)",
            label,
        ):
            return "full_name"
        # A SIGNATURE BOX IS SIGNED WITH THE NAME (intent_profile): SuccessFactors'
        # "* Electronic Signature" borrowed the sponsorship question above it
        # and was signed "Yes"; as a profile fact a stale "Yes" is corrected.
        if own_intent == "PROFILE_FULL_NAME" and field.kind in {"text", "textarea", ""} and re.search(
            r"(^|\b)(signature|sign here|imza|unterschrift|firma electronica)(\b|$)", label,
        ):
            return "full_name"
        if re.search(r"(^|\b)(first name|given name|firstname|givenname|forename)(\b|$)", label):
            return "first_name"
        if re.search(r"(^|\b)(last name|surname|family name|lastname|familyname)(\b|$)", label):
            return "last_name"
        # SpaceX: "Full Legal Name" stopped twice waiting for a rate-limited
        # model (2026-10-29).
        if re.search(r"(^|\b)(full name|full legal name|legal name|applicant name|candidate name)(\b|$)", label) \
                and not re.search(r"\b(same|different|other|previous|former|maiden)\b", label):
            return "full_name"
        if label in {"name", "your name"}:
            return "full_name"
        # "Please enter your full residential address, including street address,
        # city, state, and ZIP code" got the postcode alone (Morgan Corp, 2026-12-25).
        if re.search(r"\b(?:full|complete|current|home|residential)\b[a-z ]{0,25}\baddress\b", label) \
                and re.search(r"\bstreet\b", label) and re.search(r"\b(?:zip|post(?:al)?) ?code\b", label):
            return "street_address"
        if re.search(r"(^|\b)(postal code|postcode|post code|zip code|zip)(\b|$)", label):
            return "postal_code"
        # "Are you a current or former City of Philadelphia employee?" names an
        # employer; it was sent "Istanbul" (2026-12-25).
        if re.search(r"(^|\b)(city|town|concelho|municipality|municipio|município|localidade)(\b|$)", label) \
                and not re.search(r"\b(?:city|town|municipality) of (?!residence|birth|living|current)\w+|\b(?:employee|employed|worked)\b", label):
            return "city"
        # "State" the noun, not the verb: Ryanair's "Please state your
        # gender?" was given the applicant's province, "Istanbul".
        # "Immigration status in selected country/region" (Amazon) is a status.
        if re.search(r"(^|\b)(state|province|region)(\b|$)", label) and not re.search(
            r"\b(please state|(?:i|we|hereby) state|state (your|the|whether|if|which|why|how|any|what|in|on|a))\b", label
        ) and not re.search(r"\b(status|immigration|visa|permit|authori[sz]\w*|sponsor\w*|citizenship)\b", label) \
                and not re.search(
                    # "Kraj/region" is Polish for Country/region (Allegro): read
                    # as a state, its 100-country list got Australia (2026-11-06).
                    r"\b(country|countries|kraj|land|pais|pays|paese|ulke|maa|valsts|salis|orszag|krajina|zeme|"
                    r"tara|drzava|nation|landes)\b", label):
            return "state"
        # Address Line 2 is not a contact-phone fallback. Broad wrappers on
        # SuccessFactors can contain Cell Phone above Address Line 2; treating
        # surrounding text as ownership wrote +90... into the address field.
        if re.search(
            r"(^|\b)(address line [23]|address [23]|street address 2|second address line|2nd address line|"
            r"adresszusatz|addresszusatz)(\b|$)",
            label,
        ):
            return ""
        # A HOUSE NUMBER IS ITS OWN FACT.
        #
        # Dutch and German forms split the address: "Straat" takes the street
        # and "Nr." takes the house number. Nothing here knew "Nr.", so a
        # REQUIRED field ("Dit veld is verplicht") was walked past in silence
        # on a live Trustteam application while the street beside it was
        # answered. It is never guessed: an address the applicant does not live
        # at is a false statement, so an empty profile leaves this to them.
        if re.search(
            r"(^|\b)(huisnummer|huisnr|house number|street number|"
            r"hausnummer|haus nr|numero civico|numero de rue|bina no|kapi no|"
            r"building number)(\b|$)",
            label,
        ):
            # ONE BOX FOR BOTH is the street line: R&S "Street, House number"
            # / "Straße, Hausnummer" read as house_number contradicted its own
            # "Address" field eight times per pass.
            if re.search(r"(^|\b)(street|strasse|straße|straat|rue|calle|via|sokak|cadde)(\b|$)", label):
                return "street_address"
            return "house_number"
        # "No" IS THE ANSWER WORD BEFORE IT IS AN ABBREVIATION. The bare
        # tokens used to sit in the pattern above, so every label containing
        # the word "no" became a house number: Rippling renders the chosen
        # option as the next control's label, the sponsorship dropdown arrived
        # labelled "No", and the profile firewall tried to write "Istanbul"
        # into a Yes/No control -- which stopped the whole application.
        if re.fullmatch(
            r"(?:nr|no|num|nro|n)[.:°]?(?:\s*[/-]?\s*(?:nr|no)[.:°]?)?",
            label.strip(),
        ) and AnswerSelectionMixin._context_asks_for_house_number(field):
            return "house_number"
        # "Email address" must not be treated as street address.
        if label == "address" or re.search(
            r"(^|\b)(street address|address line 1|street and number|"
            r"indirizzo di domicilio|indirizzo di residenza|indirizzo completo"
            # RFA (Greenhouse): "Please insert your current personal address
            # as shown in the description." went to the models (2026-12-21).
            r"|(?:your|current|personal|home|residential|postal|mailing)\s+(?:current\s+|personal\s+|home\s+)*address"
            r"|(?:wohnadresse|wohnanschrift|anschrift|adresse))(\b|$)",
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
        # Nor is the title OF a diploma, degree or thesis: SuccessFactors'
        # "Exact title of your last / expected Diploma" was answered "Mr".
        if re.search(
            r"\btitle\b.*\b(diploma|degree|thesis|dissertation|qualification|certificate|"
            r"programme|program|course|studies|study|abschluss|diplom|dipl[oô]me|titulo|titolo)\b"
            r"|\b(diploma|degree|thesis|dissertation|course|abschluss|diplom)\s+title\b",
            label,
        ):
            return ""
        # Personio (Recipharm) asks "Geschlecht*": English-only words sent a
        # required question the profile answers to the sensitive-fact policy,
        # which stopped the run before E-Mail was written.
        if label in {"gender", "sex"} or re.search(
            r"(^|\b)(gender|sex|geschlecht|sexe|sesso|genero|geslacht|plec|cinsiyet)(\b|$)", label
        ):
            return "gender"
        if re.search(r"(^|\b)(title|honorific|salutation)(\b|$)", label):
            return "honorific"
        # UltiPro captions the box "Middle" alone.
        if re.search(r"(^|\b)(middle name|middle initial|tussenvoegsel|voorvoegsel|name prefix|infix|name infix|surname prefix)(\b|$)", label) or re.fullmatch(r"middle\s*\*?", label):
            return "middle_name"
        # A NAME'S PREFIX IS NOT A DIAL PREFIX. Oracle's "Prefix" and "Preferred
        # Prefix (If different from legal name)" got "+90" (DLL, 2026-12-12).
        if is_name_prefix(label, context):
            return "middle_name"
        if re.search(r"(^|\b)(preferred name)(\b|$)", label):
            return "preferred_name"
        return ""

    @staticmethod
    def _context_asks_for_house_number(field: DetectedField) -> bool:
        """Does the form around this control split the number off the street?"""
        context = normalize_text(str(getattr(field, "context_text", "") or "")[:400])
        # normalize_text keeps punctuation: the label reads "straat nr. dit
        # veld is verplicht", so a plain word boundary is what matches here.
        return bool(re.search(
            r"(^|\s)(nr|huisnummer|huisnr|hausnummer|house number|"
            r"street number|numero civico|bina no|kapi no)[.:,]?(\s|$)",
            context,
        ))

    def _job_in_home_country(self, personal: dict) -> bool:
        """Is this advert in the country the applicant lives in?

        An advert with no location is NOT home: the district is offered only
        where it is read, and everywhere else the city is the safer answer.
        """
        try:
            from ..profile import ProfileStore

            home = ProfileStore.country_from_text(
                str(personal.get("country_residence") or personal.get("country") or "")
            )
            where = ProfileStore.country_from_text(
                str(getattr(getattr(self, "job", None), "location", "") or "")
            )
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_job_in_home_country")
            return False
        return bool(home and where and home == where)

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
        street_name = str(personal.get("street_name") or "").strip()
        street = str(personal.get("street_address") or personal.get("address") or "").strip()
        if not street and (district or city or country):
            parts=[]
            for item in (district, city, country):
                if item and normalize_text(item) not in {normalize_text(x) for x in parts}:
                    parts.append(item)
            street = ", ".join(parts)
        # A DISTRICT IS ONLY READ WHERE IT MEANS SOMETHING.
        #
        # "Kadikoy, Istanbul, Türkiye" is a neighbourhood, and abroad it is
        # noise: a Danish Teamtailor form runs its address box through Google
        # Places, which answers that string with a shopping centre, a beach and
        # a metro station -- never with what was typed. The city resolves on
        # the first try ("Istanbul, Turkey"), and it is the granularity a
        # foreign employer reads. In the applicant's own country the full
        # address stands.
        if street and city and not self._job_in_home_country(personal):
            street = city
            # ONE BOX THAT ASKS FOR THE COUNTRY GETS THE COUNTRY. Workable's
            # single Address box says "Include your city, region, and
            # country"; "Istanbul" alone reads as a town somewhere.
            own_words = normalize_text(f"{field.label} {str(field.context_text or '')[:300]}")
            if country and re.search(r"\b(country|land|pays|pais|paese|ulke|kraj)\b", own_words):
                shown_country = applicant.country(country).english or country
                street = f"{city}, {shown_country}"
        # A BOX THAT ASKS FOR THE WHOLE ADDRESS GETS IT. Zscaler (Greenhouse)
        # refused "Kadikoy, Istanbul, Türkiye" with "Please enter your full
        # address including city, state/region, country, and postal/pin code"
        # and the page agent retyped it seven times (2026-10-28).
        asks_full = normalize_text(f"{field.label} {getattr(field, 'error', '') or ''}")
        postal = str(personal.get("postal_code") or "").strip()
        if postal and (
            re.search(r"\b(full address|complete address|postal|post code|postcode|zip|pin code"
                      r"|home address|residential address|mailing address|permanent address)\b", asks_full)
            or re.search(r"\b(full|complete) (home )?address\b", normalize_text(str(field.context_text or "")[:600]))
        ):
            shown_country = applicant.country(country).english or country
            parts = [p for p in (street_name or district, f"{postal} {city}".strip(), state if normalize_text(state) != normalize_text(city) else "", shown_country) if p]
            street = ", ".join(parts)
        # A FORM THAT ASKS FOR THE NUMBER SEPARATELY ASKS FOR A STREET.
        #
        # Dutch and German forms split "Straat" + "Nr.", and the joined-address
        # answer put the CITY in the street box, beside a City box holding the
        # same word. Where the profile names a street, that is what a street
        # box gets; the joined address stays for the forms that ask for one.
        if street_name and self._context_asks_for_house_number(field):
            street = street_name
        phone = re.sub(r"\D+", "", str(personal.get("phone") or ""))
        birth = str(personal.get("date_of_birth") or "").strip()
        date_part = str(getattr(field, "date_part", "") or "")
        if birth and not date_part and field.options and field.kind in {"select", "combobox"}:
            # "Date of birth: Day / Month" (PageUp): three lists the extractor
            # did not mark as parts. The whole "15/01/2000" was matched against
            # 1..31 and the Day list got "1"; Month got nothing.
            words = normalize_text(str(field.label or "")).split()
            date_part = next(
                (name for name, vocab in self._DATE_SECTION_WORDS.items() if words and words[-1] in vocab),
                "",
            )
        if birth and date_part:
            # ONE PART OF A SPLIT DATE IS ONE OF THE SITE'S OWN OPTIONS.
            # reteinformaticalavoro's Mese list says "Lug" -- not "07", and not
            # the 15/01/2000 a whole-date box takes. A part the record does not
            # state, or the list does not offer, stays empty: a birth date is
            # copied or left to the applicant, never estimated.
            birth = _date_part_option(field.options, date_part, birth) or ""
        elif birth:
            # _format_birth_date_for_field() reshapes the canonical
            # YYYY-MM-DD to whatever the control asks for (native date input,
            # dd/mm/yyyy, mm/dd/yyyy, dd.mm.jjjj ...). It existed but was never
            # wired to a caller before V102.
            birth = _format_birth_date_for_field(
                birth, field, str(getattr(self.job, "location", "") or "")
            )
        values = {
            "first_name": first,
            "last_name": last,
            "full_name": full,
            "full_name_last_first": ", ".join(x for x in (last, first) if x),
            "email": str(personal.get("email") or "").strip(),
            "phone": phone,
            "phone_area_code": (lambda d: (d[len(applicant.dial()):] if applicant.is_international(d) else d.lstrip("0"))[:3])(
                re.sub(r"\D", "", phone)) if phone else "",
            "date_of_birth": birth,
            "linkedin_url": str(personal.get("linkedin_url") or "").strip(),
            # A WEB PRESENCE HE DOES HAVE. The profile carries no personal
            # site, so a REQUIRED "Website / Portfolio" (Comeet/Webbing) had
            # no value, and the run abandoned a whole application over a box
            # a person would fill with their LinkedIn in two seconds.
            "website": str(
                personal.get("website")
                or personal.get("portfolio")
                or personal.get("linkedin_url")
                or ""
            ).strip(),
            "postal_code": str(personal.get("postal_code") or "").strip(),
            # "Your current location (city and country)" wants both (Deloitte).
            "city": f"{city}, {applicant.country(country).english or country}" if (
                city and country and field.kind in {"text", "textarea"} and not field.options
                and re.search(r"\b(?:city|town) (?:and |or )?country\b", normalize_text(str(field.label or "")))
            ) else city,
            "state": state,
            "street_address": street,
            "house_number": str(
                personal.get("house_number")
                or personal.get("building_number")
                or ""
            ).strip(),
            # Return the site's own option: US lists commonly say Cell.
            # No device on offer (BMO: Business/Personal x Primary/Secondary):
            # the applicant's own number is personal and primary.
            # A mobile row in any wording wins before Home/Primary: Alter Domus
            # got "Home" for a mobile number.
            "phone_type": next((str(option) for alias in (
                "mobile", "cell", "cell phone", "cellular", "mobile phone", "mobil", "cep", "personal mobile",
            ) for option in field.options if normalize_text(str(option)) == alias), next(
                (str(option) for option in field.options
                 if re.search(r"\b(mobile|cell|cellular|handy|mobil|cep)\b", normalize_text(str(option)))), next(
                (str(option) for alias in ("personal primary", "personal", "home", "primary")
                 for option in field.options if normalize_text(str(option)) == alias), "Mobile"))),
            "gender": str(personal.get("gender") or personal.get("sex") or "").strip(),
            "honorific": str(personal.get("honorific") or personal.get("title") or "").strip(),
            "professional_title": str(personal.get("current_position_title") or personal.get("current_job_title") or "").strip(),
            # The applicant has none. A REQUIRED box gets "N/A" -- the truth, not a name
            # (Insight "Middle Name or Initial *" stopped the job, 2026-12-21);
            # an optional one stays blank (filler).
            "middle_name": str(personal.get("middle_name") or "").strip()
                or ("N/A" if field.required and field.kind in {"text", ""} else ""),
            "preferred_name": str(personal.get("preferred_name") or first or "").strip(),
        }
        if semantic == "social_profile":
            squeezed = normalize_text(field.label).replace(" ", "")
            network = next((name for name in (
                "twitter", "facebook", "instagram", "github", "gitlab", "xing",
                "stackoverflow", "behance", "dribbble", "tiktok", "youtube",
            ) if name in squeezed), "twitter")
            value = str(personal.get(f"{network}_url") or personal.get(network) or "").strip()
            return value or None
        value = str(values.get(semantic) or "").strip()
        # One box that names city, country and postal code wants all three
        # (Breezy got the postal code alone, 2026-12-27).
        if semantic in {"city", "country", "state", "postal_code"} and field.kind in {"text", "textarea"} and not field.options:
            asked = normalize_text(str(field.label or ""))
            if all(re.search(rx, asked) for rx in (
                    r"\b(?:city|town)\b", r"\bcountry\b", r"\b(?:zip|postal|post) ?code\b")):
                parts = (city, applicant.country(country).english or country, values["postal_code"])
                return ", ".join(str(p).strip() for p in parts if str(p or "").strip())
        if (
            semantic == "website" and value and not field.required
            and not str(personal.get("website") or personal.get("portfolio") or "").strip()
        ):
            # The LinkedIn stand-in is for a REQUIRED website box only. On
            # Revolut's optional "Show us your work" every write opened a new
            # empty row and ten rows of the same LinkedIn link piled up.
            return None
        return value or None

    def _answer_shape_safe(self, field: DetectedField, answer: str) -> bool:
        """Reject obviously cross-wired answers before they ever touch the DOM."""
        value = str(answer or "").strip()
        if not value:
            return False
        if self._is_explicit_blank_field(field):
            return False
        # A bare count does not answer "...? Please also detail ...": Long
        # View's textarea got "3" for a question that asked for the story too.
        if (
            field.kind == "textarea"
            and re.fullmatch(r"\d+(?:[.,]\d+)?\+?", value)
            and asks_for_detail(field.label)
        ):
            return False
        # Nor does a remembered "Yes": the same question asked as a radio
        # elsewhere stores a token, and reused here it answers a box that
        # asked WHY.
        if (
            field.kind in {"text", "textarea"}
            and not field.options
            and is_bare_boolean(value)
            and not bare_no_is_asked_for(field.label, value)
            and asks_for_detail(f"{field.label} {field.context_text[:200]}")
        ):
            return False
        # A LONE TICK BOX TAKES A TICK. Ubisoft's "I agree to share my gender
        # data" was handed "Male" from the profile memory; nothing could be
        # written and a finished application stopped (2026-12-12).
        if (
            field.kind == "checkbox" and not field.options and bool_value(value) is None
            and normalize_text(value) not in {"check", "checked", "on", "agree", "accept", "uncheck", "unchecked", "off"}
            and normalize_text(value) not in normalize_text(str(field.label or ""))
        ):
            print(f"      [SHAPE] tek onay kutusu işaret alır, {value[:30]!r} değil: {str(field.label or '')[:60]}")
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
        if semantic in {"first_name", "last_name", "full_name", "full_name_last_first", "middle_name", "preferred_name"}:
            return len(value) <= 110 and "@" not in value and "\n" not in value and not any(x in low for x in paragraph_markers)
        if semantic == "social_profile":
            # A handle or its URL -- never another network's profile.
            return " " not in value and len(value) <= 200 and "linkedin.com" not in low
        if semantic in {"linkedin_url", "website"} or field.kind == "url":
            return bool(re.match(r"^https?://", value, re.I)) and " " not in value
        if semantic == "street_address":
            return len(value) <= 220 and not any(x in low for x in paragraph_markers) and value.count("\n") <= 1
        if semantic == "gender":
            return low in {"male", "man", "m", "erkek", "female", "woman", "f", "kadin", "kadın", "other", "non binary", "non-binary"}
        if semantic == "house_number":
            # Short, one line, and not another fact that wandered in (an email,
            # a phone number, a paragraph). What it SAYS is the applicant's
            # business -- the profile answers this box, and it is theirs to
            # decide how much of an address a job form gets.
            return (
                len(value) <= 20
                and "@" not in value
                and "\n" not in value
                and len(re.sub(r"\D+", "", value)) <= 12
                and not any(x in low for x in paragraph_markers)
            )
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

        The label comes from the extractor, not from a private DOM walk. The old
        walk looked for a label inside the input's own wrapper div; Lever puts
        "Current company" in a sibling div, so the CV parser's NORTHWIND stayed in
        the box on a profile that says currently_employed=false.
        """
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception:
            personal = {}
        if personal.get("currently_employed") is not False:
            return 0
        markers = (
            "current company", "current employer", "present employer",
            "current job title", "current title", "present job title",
            "current position title",
        )
        neutral = {
            "not currently employed", "not employed", "unemployed",
            "n a", "na", "not applicable", "none",
        }
        changed = 0
        for field in self.extract_fields():
            if field.kind not in {"text", "textarea"}:
                continue
            value = normalize_text(str(field.value or ""))
            if not value or value in neutral:
                continue
            if not any(marker in normalize_text(field.label) for marker in markers):
                continue
            # The operator typed it during a pause: their word, not autofill.
            if self._manual_lock_active(field):
                continue
            try:
                target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                if target.count():
                    target.fill("", timeout=1800)
                    changed += 1
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_clear_stale_current_employment_values")
        return changed
