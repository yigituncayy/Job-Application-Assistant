"""What the form still refuses to accept, and why.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant
from ..probe.vendor_frames import app_frames

from .... import obs
from ..models import DetectedField
from ..utils import find_option, normalize_text
import re
from typing import Any
from .common import (
    Scope,
)
from .constants import FormEngineConstants


class ValidationMixin(FormEngineConstants):
    """What the form still refuses to accept, and why."""

    def _emptied_editor_done(self, field: DetectedField) -> bool:
        """An "Add" editor left empty because every record is already listed."""
        if str(field.error or "").strip() or field.kind not in {"select", "combobox", "text"}:
            return False
        shown = str(field.value or "").strip()
        if shown and not self._looks_like_placeholder(shown) and not re.match(r"(?i)(?:please )?(?:select|choose)\b", shown):
            return False
        # The last "Add" empties the editor after the filler is done with it.
        if field.required and self._completed_operations.get(self._operation_key(field)):
            try:
                self._repeat_row_answer(field, observe_only=True)
            except Exception as _obs_exc:  # noqa: BLE001 - advisory
                obs.swallowed(_obs_exc, "_emptied_editor_done")
        return self._operation_key(field) in (getattr(self, "_listed_editor_operations", None) or ())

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
        from .answer_selection import not_a_question

        for candidate in fields:
            if candidate.kind in {"select", "combobox"}:
                continue
            hint = normalize_text(f"{candidate.label} {candidate.context_text[:240]}")
            if candidate.kind == "tel" or any(token in hint for token in (
                "phone", "mobile", "telephone", "telefon", "telefono", "teléfono"
            )):
                digits = self._phone_digits(candidate.value)
                if applicant.is_international(digits) and self._field_effectively_answered(candidate):
                    full_international_phone_present = True
                    break

        for field in fields:
            if self._split_radio_half_answered(field, fields):
                continue
            # Synmatch's "Your CV" (Replace CV / Remove CV) is "invalid" as an
            # empty radio group; it asks nothing.
            if not field.required and not_a_question(field):
                continue
            from .answer_selection import answered_by_twin

            if self._emptied_editor_done(field) or answered_by_twin(field, fields):
                continue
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
                    (applicant.dial() and applicant.dial_code() in str(field.value or ""))
                    or applicant.phone_country().named_in(current)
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
                # Left empty on purpose, and the page names no fault: ADP keeps
                # aria-invalid="true" over an empty message ("Did someone refer
                # you ... provide their name"), and the coverage audit already
                # accepts it (2026-12-25).
                if not field.required and not str(field.error or "").strip() \
                        and op_key in getattr(self, "_resolved_blank_operations", set()):
                    continue
                if self._inactive_followup(field, fields):
                    continue
                unresolved.append(field)
        return unresolved

    def _inactive_followup(self, field, fields) -> bool:
        """A follow-up whose condition is off is not a question, starred or not.

        Shopware's required "Wenn Ja" sits under a permit question answered
        "Nein"; the filler skipped it as inactive and this audit then held
        Submit for it, twice, until the job was left. Only a rendered error
        message overrules the dependency.
        """
        if str(field.error or "").strip():
            return False
        try:
            return self._agent_dependency_state(fields, field)[0] == "inactive"
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_inactive_followup")
            return False

    @staticmethod
    def _split_radio_half_answered(field, fields) -> bool:
        """ONE QUESTION SPLIT INTO ONE-ROW RADIO GROUPS.

        Taleo's "Resume Upload Selection" is two radios with different names;
        choosing one leaves the other empty and "invalid", and it blocked Next
        as unanswered (Scripps). The empty half of an answered pair is answered.
        """
        def single(f) -> bool:
            return f.kind == "radio" and len([o for o in (f.options or []) if str(o).strip()]) == 1
        if field.required or not single(field) or str(field.value or "").strip():
            return False
        label = str(field.label or "").strip().casefold()
        return bool(label) and any(
            other is not field and single(other) and str(other.value or "").strip()
            and str(other.label or "").strip().casefold() == label
            for other in fields
        )

    def correct_self_identification(self) -> list[str]:
        """Veteran / disability answers the record denies, put right before Next/Submit.

        Whatever wrote them -- a stray click on an open list, the site, a
        draft -- "Yes, I have a disability" and "I identify as a protected
        veteran" are claims about the person (three went out, 2026-12-25).
        Returns the labels that still claim it.
        """
        from ..ai.option_matching import _explicit_sensitive_answer
        from ..ai.policy_demographics import _polar_sentence_option, _stated_polarity

        def false_claims() -> list[tuple[Any, str]]:
            found = []
            for field in self.extract_fields():
                if field.kind not in {"select", "combobox", "radio"} or not str(field.value or "").strip():
                    continue
                topic = re.search(r"(?i)\bveterans?\b|\bdisabilit(?:y|ies)\b", f"{field.label} {field.value}")
                if not topic:
                    continue
                stated = _explicit_sensitive_answer(topic.group(0), {}, {"personal": dict(self.answer_engine.profile.personal)})
                if not stated or _stated_polarity(stated[0]) is not False:
                    continue
                value = re.split(r"(?i),?\s+(?:but|just not)\b", str(field.value))[0]
                if re.match(r"(?i)\s*(?:yes\b|i (?:am|identify|have)\b)", value) and _stated_polarity(value) is not False:
                    found.append((field, stated[0]))
            return found

        try:
            wrong = false_claims()
            for field, stated in wrong:
                rows = [str(o) for o in (field.options or self._discover_live_options(field) or [])]
                row = next((o for o in rows if normalize_text(o) == normalize_text(stated)), None) \
                    or _polar_sentence_option(rows, wanted=False)
                print(f"      [TRUTH-GATE] {field.label[:60]}: '{str(field.value)[:60]}' kayda aykırı -> {row or 'satır yok'}")
                if row:
                    try:
                        self.fill_field(field, row)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "correct_self_identification.write")
            return [str(field.label or "")[:120] for field, _ in false_claims()] if wrong else []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "correct_self_identification")
            return []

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
            # AN UPLOADED FILE NAMES ITS SLOT. skeeled renames the cover-letter
            # card to "Zoe_Samp…Letter.pdf" and empties the input; counted as
            # an unanswered ".pdf" question, it held Submit (MINUSINES x3).
            if field.kind == "file" and re.search(
                    r"\.(pdf|docx?|odt|rtf|txt|jpe?g|png|bmp)\s*$", str(field.label or ""), re.I):
                continue
            from .answer_selection import not_a_question

            if not field.required and not_a_question(field):
                continue
            if self._split_radio_half_answered(field, fields):
                continue
            from .answer_selection import answered_by_twin

            if self._emptied_editor_done(field) or answered_by_twin(field, fields):
                unresolved_ops.discard(self._operation_key(field))
                continue
            # A LIST'S FILTER BOX IS NOT A QUESTION. COMSOL's "Filter by
            # Discipline" narrows the rows of the question below it and
            # blocked Submit as unanswered.
            if not field.required and re.match(
                r"(?i)^\s*(filter|search|sort)(\s+by)?\b|^\s*(suche|filtern|filtrer|filtrar|buscar|cerca)\b",
                str(field.label or ""),
            ):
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
            # A DECISION TO LEAVE IT EMPTY IS AN ANSWER.
            #
            # `_mark_deliberate_blank` has recorded these since Infoniqa, but
            # nothing here read the set: an optional radio two routes agreed to
            # skip still met `_optional_field_worth_ai` below and blocked Next
            # until the run gave up. `valid` is False for every empty choice
            # group, so only a rendered error message overrules the decision.
            from .answer_selection import not_a_question

            if (
                not field.required
                and not str(field.error or "").strip()
                and (op_key in getattr(self, "_resolved_blank_operations", set()) or not_a_question(field))
            ):
                unresolved_ops.discard(op_key)
                continue
            # A FOLLOW-UP WHOSE CONDITION IS OFF IS NOT A QUESTION. Rippling's
            # 'If "Czech" is selected ...' under "English" was skipped by the
            # filler and then blocked Submit here as unanswered.
            if self._inactive_followup(field, fields):
                unresolved_ops.discard(op_key)
                continue
            # AN OPTIONAL PLACE THE LIST DOES NOT OFFER IS LEFT BLANK. UltiPro
            # (Germain) asks an optional "Country" from eight North American
            # rows; there is no Türkiye to pick, nothing true to choose, and
            # the gate blocked Submit waiting for an AI pass that could only
            # invent one.
            if not field.required and not has_error and field.kind in {"select", "combobox"} and field.options:
                rows = [normalize_text(str(o)) for o in field.options]
                own_country = any(applicant.home().mentioned_in(r) or applicant.citizenship().mentioned_in(r) for r in rows)
                country_box = bool(re.fullmatch(
                    r"(country|country of residence|country/region|country or region|nationality|citizenship)\s*\*?",
                    normalize_text(str(field.label or "")),
                ))
                missing = False
                if country_box:
                    missing = not own_country
                elif self._semantic_profile_kind(field) in {"state", "city"}:
                    wanted = str(self._deterministic_profile_answer(field) or "").strip()
                    missing = bool(wanted) and not own_country and not find_option(wanted, list(field.options))
                if missing:
                    unresolved_ops.discard(op_key)
                    continue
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
            # An OPTIONAL language list with one language of three is still an
            # incomplete answer (careers-page.com LUZA went out that way).
            short_list = self._multi_select_short_of_record(field)
            if field.required or has_error or unresolved_question or short_list:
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
              const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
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
                if(el.closest?.('footer,[role="contentinfo"]')) return false; if(window.__EAA?.friendForm?.(el)) return false; if(/save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|refer[-_ ]?a[-_ ]?friend|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert/i.test([el.id,el.name,el.getAttribute?.('aria-label')].join(' '))) return false; { let near=el.parentElement; for(let d=0; near && d<4; d+=1, near=near.parentElement){ const said=String(near.innerText||'').slice(0,300); if(/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?)\b/i.test(said)) return false; } }
                const owner=el.closest?.('[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                return !owner || !!owner.closest?.('[data-eaa-application-root="1"]');
              };
              const req=/(missing entry for required field|this (?:info|field) is required|field is required|required field|please select|please choose|please enter|must be selected|must be accepted|cannot be blank|is mandatory|erforderlich|pflichtfeld|obligatoire|requerido|obbligatorio|verplicht|(?:pole|jest) wymagane|wymagane pole)/i;
              const instruction=/^please enter (?:your )?(?:contact information|details about your (?:work|education)|work and education history)\b|^please (?:enter|complete|provide|fill in) .{0,80}\b(?:fields?|section|boxes) below\b|^please (?:select|choose) (?:at least|a minimum of) \d+ (?:and |, )?(?:up to|a maximum|at most|no more than)\b|^please (?:select|choose|enter|pick) .{1,40}\bif (?:you|your|it|the)\b.{0,60}\b(?:cannot|can.?t|do not|don.?t|not|isn.?t|unable)\b/i;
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
              // THE MESSAGE'S OWN CONTROL ALREADY HOLDS AN ANSWER. Greenhouse
              // keeps "This field is required." under a chosen react-select
              // value until submit re-validates (a real mouse selection
              // leaves it too); read as a blank field, the whole screening
              // block was reported unanswered on a finished form.
              const holdsAnswer=control=>{
                if(!control) return false;
                const type=String(control.type||'').toLowerCase();
                if(type==='checkbox'||type==='radio'){
                  const name=control.name;
                  const peers=name?[...document.querySelectorAll(`input[name="${(window.__eaaEsc||CSS.escape)(name)}"]`)]:[control];
                  return peers.some(x=>x.checked);
                }
                if(control.getAttribute?.('aria-checked')==='true') return true;
                if(control.tagName==='SELECT'){
                  const opt=control.options?.[control.selectedIndex];
                  return !!(clean(control.value) && clean(opt?.text));
                }
                if(clean(control.value||'')) return true;
                const chosen=control.closest?.('[class*="value-container" i],[class*="valueContainer" i],.v-field__input')
                  ?.querySelector?.('[class*="single-value" i],[class*="singleValue" i],.ng-value-label,[class*="multi-value" i],[class*="multiValue" i],.v-autocomplete__selection,.v-select__selection,.v-combobox__selection,.ant-select-selection-item')
                  || (n=>{for(let a=n?.parentElement,d=0;a&&d<4;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==n&&x.type!=='hidden'))break;const s=a.querySelector('[class*="single-value" i],[class*="singleValue" i],.ng-value-label');if(s)return s;}return null;})(control);
                return !!(chosen && clean(chosen.innerText||chosen.textContent||''));
              };
              const ownerOf=el=>{
                const id=clean(el.id||'');
                if(id){
                  const described=[...document.querySelectorAll('[aria-describedby],[aria-errormessage]')]
                    .find(control=>clean(
                      `${control.getAttribute('aria-describedby')||''} ${control.getAttribute('aria-errormessage')||''}`
                    ).split(' ').includes(id));
                  if(described) return described;
                }
                return null;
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
                // THE QUESTION'S OWN WORDS ARE NOT ITS ERROR. Pinpoint writes
                // "Please enter a numeric amount" inside the <label>; the
                // finished form was held as "3.Questions" (Morgan Corp).
                {
                  const inside=el.closest?.('label'); if(inside && holdsAnswer(inside.control)) continue;
                  const lab=inside?null:(el.querySelector?.('label')||el.querySelector?.('legend')), said=lab?clean(lab.innerText||lab.textContent||''):'';
                  if(said && !req.test(text.replace(said,' '))) continue;
                }
                // An empty list's placeholder is not its error: Dilawri's optional Province
                // (react-select, "Please select" tied by aria-describedby) blocked Submit.
                if(el.closest?.('[class*="placeholder" i],[id$="-placeholder"]')) continue;
                { const ph=[...(el.querySelectorAll?.('[class*="placeholder" i],[id$="-placeholder"]')||[])].map(x=>clean(x.innerText||x.textContent||'')).filter(Boolean);
                  if(ph.length && !req.test(ph.reduce((t,x)=>t.replace(x,' '),text))) continue; }
                // A question's description is not its error (Zscaler/Greenhouse:
                // "Please enter your full address including ... postal/pin code"
                // under Home Address held a finished form).
                if(el.closest?.('[class*="description" i],[class*="help-text" i],[class*="helper" i],[class*="hint" i],[id$="-description"],[id$="_help"],[class^="help-"]')
                   && !el.closest?.('[class*="error" i],[role="alert"],[class*="invalid" i]')) continue;
                { const d=el.querySelector?.('[class*="description" i],[id$="-description"],[id$="_help"],[class^="help-"]'); if(d && clean(d.innerText||d.textContent||'')===text) continue; }
                // A step legend ("Required fields", "* indicates a required
                // field") is not a message (Amazon Work Eligibility).
                if(/\brequired fields\s*\.?$|\b(?:indicates|denotes)\s+(?:a\s+)?required field/i.test(text)) continue;
                // A section's instruction ("Please enter your home address."
                // in Oracle's <legend>) is not a validation message.
                if(el.closest?.('legend,h1,h2,h3,h4,h5,h6,[class*="instruction" i]')) continue;
                // A question's own heading ("Please select one option: *",
                // Thales) is not its error: messages do not end in ":"/"*"/"?".
                // Lever ends its required question in "✱" (Finom: held a chosen C1).
                if(/[:?*✱＊]\s*$/.test(text) || /(^|[\s_-])label/i.test(String(el.className||''))) continue;
                // "PLEASE SELECT YOUR LEVEL OF ENGLISH" IS THE QUESTION. Curium
                // (SuccessFactors) held a finished form on two answered radio
                // groups whose own label reads like the message.
                {
                  let groups=[];
                  for(let n=el,d=0;n&&d<5&&!groups.length;d+=1,n=n.parentElement) groups=[...n.querySelectorAll('[role="radiogroup"]')];
                  if(groups.length===1 && groups[0].querySelector('[role="radio"][aria-checked="true"],input[type="radio"]:checked')) continue;
                }
                const explicit=/missing entry for required field\s*:/i.test(text);
                // A PARAGRAPH IS NOT A MESSAGE. Thales' diversity notice ends
                // "...If you prefer not to disclose this information, please
                // select 'Prefer not to say.'" and held an answered Gender.
                if(!explicit && text.length>160) continue;
                if(!explicit && !ownsRequiredControl(el)) continue;
                if(!explicit && holdsAnswer(ownerOf(el))) continue;
                // No aria link: the one control of the message's own block.
                if(!explicit){
                  const block=el.closest?.('[class*="form-group" i],[class*="field" i],fieldset');
                  const own=block?[...block.querySelectorAll('input:not([type="hidden"]),textarea,select')].filter(visible):[];
                  if(own.length===1 && holdsAnswer(own[0])) continue;
                }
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
            scopes.extend([f for f in app_frames(self.page) if f is not self.page.main_frame])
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
              const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
              const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
              const visible=el=>{
                if(!el) return false;
                const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                return r.width>0 && r.height>0 && st.display!=='none' && st.visibility!=='hidden';
              };
              const req=/(missing entry for required field|this (?:info|field) is required|field is required|required field|please select|please choose|please enter|must be selected|cannot be blank|is mandatory)/i;
              let count=0;
              const nodes=[...document.querySelectorAll('[role="alert"],[aria-live],[class*="error" i],[class*="invalid" i],p,span,small,div,li')]
                .filter(el=>visible(el) && req.test(clean(el.innerText||el.textContent||'')))
                .filter(el=>!el.closest?.('legend,h1,h2,h3,h4,h5,h6,[class*="instruction" i]'));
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
            scopes.extend([f for f in app_frames(self.page) if f is not self.page.main_frame])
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
                      const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                      const norm=v=>clean(v).normalize('NFKD')
                        .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                      const visible=el=>{
                        if(!el) return false;
                        const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                        // A readonly decoy a few pixels wide (autofill trap,
                        // ApplyToEducation id="username" class="dummy") is
                        // not a field; extract_fields drops it the same way.
                        if(el.readOnly && /^(input|textarea)$/i.test(el.tagName)
                           && /^(|text|email|tel|search|url)$/i.test(el.type||'')
                           && (r.width<=4 || r.height<=4)) return false;
                        // A readonly textarea is text to read (terms), not a field.
                        if(el.readOnly && /^textarea$/i.test(el.tagName)) return false;
                        return r.width>0 && r.height>0
                          && st.clip!=='rect(0px, 0px, 0px, 0px)'
                          && st.clipPath!=='inset(50%)'
                          && st.display!=='none' && st.visibility!=='hidden';
                      };
                      const applicationRoot=document.querySelector('[data-eaa-application-root="1"]');
                      const inApplication=el=>{
                        if(applicationRoot && !applicationRoot.contains(el)) return false;
                        if(el.closest?.('footer,[role="contentinfo"]')) return false; if(window.__EAA?.friendForm?.(el)) return false; if(/save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|refer[-_ ]?a[-_ ]?friend|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert/i.test([el.id,el.name,el.getAttribute?.('aria-label')].join(' '))) return false; { let near=el.parentElement; for(let d=0; near && d<4; d+=1, near=near.parentElement){ const said=String(near.innerText||'').slice(0,300); if(/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?)\b/i.test(said)) return false; } }
                        // THE SITE'S FEEDBACK WIDGET IS ITS OWN SMALL FORM.
                        // Phenom (Thales) mounts "How would you rate your
                        // experience? No rating 1 star ... Send Feedback" on
                        // the apply page; its unticked stars held Submit.
                        const widget=el.closest?.('form');
                        if(widget && /\b(rate your experience|how would you rate|send feedback)\b/i.test(clean(widget.innerText||'').slice(0,400))
                           && clean(widget.innerText||'').length<400) return false;
                        // Siemens' "Reasonable Accommodation Request (for US
                        // applicants only)" is a separate form (extract_fields).
                        if(widget && widget!==applicationRoot && !(applicationRoot && widget.contains(applicationRoot)) && !widget.querySelector('input[type="file"]')
                           && /\b(?:reasonable accommodation|accommodation request|request (?:an? )?(?:reasonable )?accommodation|accessibility (?:request|assistance))\b/i
                             .test(clean((widget.parentElement?.querySelector?.('h1,h2,h3,h4,legend')?.innerText||'')+' '+String(widget.innerText||'').slice(0,200)))) return false;
                        // A sales contact form ("Let's Connect ... Send message").
                        if(widget && widget!==applicationRoot && !(applicationRoot && widget.contains(applicationRoot)) && !widget.querySelector('input[type="file"]')
                           && /\b(?:send (?:us )?(?:a |your )?message|contact (?:us|sales)|get in touch|request (?:a )?(?:demo|quote|call(?:back)?)|talk to (?:sales|an expert|us)|book a (?:demo|call))\b/i
                             .test([...widget.querySelectorAll('button,input[type="submit"],[role="button"]')].map(b=>clean(b.innerText||b.value||'')).join(' | '))) return false;
                        const owner=el.closest?.('[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                        return !owner || !!owner.closest?.('[data-eaa-application-root="1"]');
                      };
                      const placeholder=/^[-–—_: ]*(please )?(select|select one|choose one|choose|pick|enter manually|select an option|choose an option)[-–—_: ]*$/i;
                      const reqText=/(this field is required|longer than \d+ characters|maximum of \d+ characters|too long|exceeds? (?:the )?maximum|fields? to fix|field is required|required field|missing entry for required field|please select|required selection|must be selected|must be accepted|please choose|please enter|cannot be blank|is mandatory|pflichtfeld|erforderlich|obligatoire|requerido|obligatorio|verplicht|(?:pole|jest) wymagane|wymagane pole|obligatorisk)/i;
                      const instructionRx=/^please enter (?:your )?(?:contact information|details about your (?:work|education)|work and education history)\b|^please (?:enter|complete|provide|fill in) .{0,80}\b(?:fields?|section|boxes) below\b|^please (?:select|choose) (?:at least|a minimum of) \d+ (?:and |, )?(?:up to|a maximum|at most|no more than)\b|^please (?:select|choose|enter|pick) .{1,40}\bif (?:you|your|it|the)\b.{0,60}\b(?:cannot|can.?t|do not|don.?t|not|isn.?t|unable)\b/i;
                      const strongLegalRx=/(i\s+(?:have\s+)?(?:read|understand|agree|accept|consent)|i\s+confirm|i\s+acknowledge|agree\s+to\s+(?:the\s+)?(?:privacy|terms)|accept\s+(?:the\s+)?(?:privacy|terms)|consent\s+to\s+(?:the\s+)?processing|process(?:ing)?\s+of\s+my\s+personal\s+data|privacy policy|terms and conditions|terms of use|candidate privacy|recruitment privacy|ik\s+ga\s+akkoord|ik\s+heb.*(?:gelezen|begrepen)|akkoord\s+met.*privacy|privacy\s*beleid|algemene\s+voorwaarden|toestemming.*persoonsgegevens|verwerking.*persoonsgegevens)/i;
                      const marketingRx=/(newsletter|marketing|promotional|advertis|offers|job alerts|job notifications|email updates|receive emails|send me emails|email me|sms updates|text messages)/i;
                      const futureRx=/(talent pool|talent community|future positions|future job opportunities|other suitable positions|future roles|retain my cv|retain my resume)/i;

                      const labelFor=el=>{
                        const aria=clean(el.getAttribute?.('aria-label')||'');
                        if(aria) return aria;
                        const id=el.id;
                        if(id){
                          const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`);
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
                        // extract_fields: the typeahead of a list that holds its
                        // chips, the "decline" box of an answered list.
                        if(/^(typeahead-with-chips|declined-alternative)$/.test(el.getAttribute?.('data-eaa-aux-display')||'')) return false;
                        if(el.required) return true;
                        if(el.getAttribute?.('aria-required')==='true') return true;
                        // THE CONTROL SAID NO. Thales' "I consent to receive
                        // update messages by email. *" carries aria-required=
                        // "false"; the star points at a footnote, and the gate
                        // held a finished form for a marketing opt-in.
                        if(el.getAttribute?.('aria-required')==='false') return false;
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
                        // "(not required)" says the opposite of "required" (Dstny).
                        if(/\b(not required|not mandatory|optional|nicht erforderlich|niet verplicht|facultatif|opcional|facoltativo)\b/i.test(localLabel || text)) return false;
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

                      // AN ANTI-BOT TRAP IS NOT A QUESTION. Prodrive's hidden
                      // "honeypot" box (required, pushed off screen) held a
                      // complete application at this gate. Named as a trap,
                      // hidden from assistive tech, or drawn outside the page.
                      const trapRx=/honeypot|\bhp[_-]|[_-]hp\b|leave (?:this )?(?:field )?blank|do not (?:fill|complete) this/i;
                      const isTrap=el=>{
                        const said=[labelFor(el),el.name||'',el.id||'',
                          el.getAttribute?.('aria-label')||'',el.className||''].join(' ');
                        if(trapRx.test(said)) return true;
                        if(el.closest?.('[aria-hidden="true"]')) return true;
                        const r=el.getBoundingClientRect();
                        let sy=window.scrollY;  // an inner scroller keeps window at 0 (UltiPro)
                        const above=n=>n.assignedSlot||n.parentElement||(n.getRootNode&&n.getRootNode().host)||null;
                        if(r.bottom+sy<=-100) for(let up=above(el); up; up=above(up)) if(up!==document.scrollingElement) sy+=up.scrollTop||0;
                        return r.right<=-100 || r.bottom+sy<=-100
                          || r.left>=document.documentElement.scrollWidth+100;
                      };
                      const problems=[];
                      const controls=[...document.querySelectorAll(
                        'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),'
                        +'textarea,select,[role="combobox"],[role="radio"],[role="checkbox"]'
                      )].filter(el=>visible(el)&&inApplication(el)&&!isTrap(el)&&!el.disabled&&el.getAttribute?.('aria-disabled')!=='true');  // a disabled box is not a question (Thales fitScoreNo)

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
                            const named=[...document.querySelectorAll(
                              `input[type="radio"][name="${(window.__eaaEsc||CSS.escape)(name)}"]`
                            )];
                            // Eightfold paints its own dots over hidden inputs:
                            // with none visible, the checked one still answers
                            // (Boston Scientific's location preferences, 2026-11-13).
                            group=named.filter(visible);
                            if(!group.length) group=named;
                            // Pinpoint hides the ticked input itself and leaves the
                            // unticked twin visible (Morgan Corp, 2026-12-25).
                            if(named.some(r=>r.checked)) group=named;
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
                          const on=x=>!!x.checked
                            || x.getAttribute?.('aria-checked')==='true'
                            || ['checked','on','true'].includes(
                              norm(x.getAttribute?.('data-state')||'')
                            );
                          // ONE TICK ANSWERS A REQUIRED GROUP. ALPLA's "Wie haben
                          // Sie ... erfahren?*" had Social Media ticked and the
                          // gate listed the seven unticked boxes as missing.
                          const gk=el.getAttribute?.('data-eaa-checkbox-group');
                          const base=String(el.name||'').replace(/\[[^\]]*\]$/,'');
                          let peers=gk?[...document.querySelectorAll(`[data-eaa-checkbox-group="${(window.__eaaEsc||CSS.escape)(gk)}"]`)]:[];
                          if(peers.length<2 && base && base!==String(el.name||'')){
                            peers=[...document.querySelectorAll('input[type="checkbox"]')]
                              .filter(x=>String(x.name||'').replace(/\[[^\]]*\]$/,'')===base);
                          }
                          missing=peers.length>=2 ? !peers.some(on) : !on(el);
                        }else if(el.tagName==='SELECT'){
                          const opt=el.options?.[el.selectedIndex];
                          const text=clean(opt?.text||'');
                          const value=clean(el.value||'');
                          missing=!value || placeholder.test(text) || placeholder.test(value);
                        }else if(role==='combobox' && (el=>{const hidden=s=>{const cs=getComputedStyle(s),r=s.getBoundingClientRect();return cs.display==='none'||cs.visibility==='hidden'||r.width<3||r.height<3||/select2-hidden-accessible|bs-select-hidden/.test(s.className||'');};const known=el?.closest?.('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');const host=known||el?.parentElement;if(!host)return null;const r=host.querySelector?.('[id^="select2-"][id$="-container"]');const byId=r?document.getElementById(r.id.replace(/^select2-/,'').replace(/-container$/,'')):null;if(byId?.tagName==='SELECT')return byId;if(/_chosen$/.test(host.id||'')){const c=document.getElementById(host.id.replace(/_chosen$/,''));if(c?.tagName==='SELECT')return c;}const inner=host.querySelector?.('select');if(inner&&inner!==el&&hidden(inner))return inner;let p=host.previousElementSibling;for(let i=0;p&&i<3;i++,p=p.previousElementSibling){if(p.tagName==='SELECT'&&(known||hidden(p)))return p;}const cell=host.parentElement;const marked=cell?[...cell.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]')]:[];return marked.length===1?marked[0]:null;})(el)){
                          // Select2/Chosen: the hidden native <select> holds the
                          // answer; the painted span only shows it (Michael Page).
                          const mirror=(el=>{const hidden=s=>{const cs=getComputedStyle(s),r=s.getBoundingClientRect();return cs.display==='none'||cs.visibility==='hidden'||r.width<3||r.height<3||/select2-hidden-accessible|bs-select-hidden/.test(s.className||'');};const known=el?.closest?.('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');const host=known||el?.parentElement;if(!host)return null;const r=host.querySelector?.('[id^="select2-"][id$="-container"]');const byId=r?document.getElementById(r.id.replace(/^select2-/,'').replace(/-container$/,'')):null;if(byId?.tagName==='SELECT')return byId;if(/_chosen$/.test(host.id||'')){const c=document.getElementById(host.id.replace(/_chosen$/,''));if(c?.tagName==='SELECT')return c;}const inner=host.querySelector?.('select');if(inner&&inner!==el&&hidden(inner))return inner;let p=host.previousElementSibling;for(let i=0;p&&i<3;i++,p=p.previousElementSibling){if(p.tagName==='SELECT'&&(known||hidden(p)))return p;}const cell=host.parentElement;const marked=cell?[...cell.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]')]:[];return marked.length===1?marked[0]:null;})(el);
                          const opt=mirror.options?.[mirror.selectedIndex];
                          missing=!clean(mirror.value) || placeholder.test(clean(opt?.text||''));
                        }else if(role==='combobox'
                          // Paylocity's picker input has no role; the list
                          // is declared on its wrapper.
                          || el.getAttribute?.('aria-autocomplete')==='list'
                          || el.closest?.('[aria-haspopup="listbox"]')){
                          let value=clean(
                            el.value
                            || el.getAttribute?.('aria-valuetext')
                            || el.getAttribute?.('data-value')
                            || ''
                          );
                          // A painted <div role="combobox"> shows its choice as
                          // its own text (Rippling: aria-label "Select", text
                          // "English"); it has no .value to read.
                          if((!value || placeholder.test(value)) && !/^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName)){
                            const own=clean(el.innerText||el.textContent||'');
                            // Ohio Cat's race row runs to 133 characters: only a box that
                            // holds its own option rows must not be read whole.
                            if(own && (own.length<=120 || (own.length<=400 && !el.querySelector('[role="option"],option,li')))) value=own;
                          }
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
                            // Microsoft's location picker shows its choice as a
                            // pill six levels up; stop at a box holding another
                            // control so a neighbour's chip is never borrowed.
                            for(let depth=0;owner&&depth<8;depth++,owner=owner.parentElement){
                              if(depth>0 && [...(owner.querySelectorAll?.('input:not([type="hidden"]),select,textarea')||[])].some(x=>x!==el)) break;
                              const selected=owner.querySelector?.(
                                '[class*="single-value" i],[class*="singleValue" i],.ng-value-label,'
                                +'[data-testid*="single-value" i],[class*="multi-value" i],'
                                +'[class*="multiValue" i],[data-testid*="multi-value" i],'
                                +'[class*="pills-module_label" i],[class*="pill-label" i],[class*="pill__value-text" i],[class*="chip-label" i],[class*="MuiChip-label" i],[class*="selected-option-pill" i],'
                                +'[data-selected="true"],[data-state="selected"],'
                                +'[data-state="checked"],.v-autocomplete__selection,.v-select__selection,.v-combobox__selection,.ant-select-selection-item'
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
                          // selectize/select2/chosen: the typing box stays empty,
                          // the answer is the chip row beside it and the hidden
                          // <select> behind it (Randstad traffit "Preferred location").
                          if(missing){
                            // Workday multiselect: the pill sits in selectedItemList
                            // beside the empty search input (Nadara "How Did You
                            // Hear About Us?": "1 item selected, Linkedin").
                            const chips=el.closest?.('.selectize-input,.select2-selection,.chosen-choices,[data-automation-id="multiSelectContainer"]')
                              ?.querySelector?.('.item,.select2-selection__choice,.search-choice,[data-automation-id="selectedItem"]');
                            const backing=el.id && /-selectized$/.test(el.id)
                              ? document.getElementById(el.id.replace(/-selectized$/,'')) : null;
                            if((chips && clean(chips.innerText||chips.textContent||''))
                               || (backing && backing.selectedOptions && [...backing.selectedOptions].some(o=>clean(o.value)))) missing=false;
                          }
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
                        if(missing){ problems.push(label || 'required field'); }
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
                        {  // the question's own words over an answered radio group (Curium)
                          let groups=[];
                          for(let n=el,d=0;n&&d<5&&!groups.length;d+=1,n=n.parentElement) groups=[...n.querySelectorAll('[role="radiogroup"]')];
                          if(groups.length===1 && groups[0].querySelector('[role="radio"][aria-checked="true"],input[type="radio"]:checked')) continue;
                        }
                        if(text && reqText.test(text)){
                          if(instructionRx.test(text)) continue;
                          // SuccessFactors' note block (role=note) is guidance, never a fault (Novo Nordisk).
                          if(el.closest?.('.instructionField,[role="note"]')) continue;
                          // An empty list's placeholder is not its error: Dilawri's optional Province
                          // (react-select, "Please select" tied by aria-describedby) blocked Submit.
                          if(el.closest?.('[class*="placeholder" i],[id$="-placeholder"]')) continue;
                          // ...nor the boxes around it: PrimeVue's empty optional Suffix list
                          // ("Please select") was reported from its two wrappers (Phenom).
                          { const ph=[...(el.querySelectorAll?.('[class*="placeholder" i],[id$="-placeholder"]')||[])].map(x=>clean(x.innerText||x.textContent||'')).filter(Boolean);
                            if(ph.length && !reqText.test(ph.reduce((t,x)=>t.replace(x,' '),text))) continue; }
                          // A CONDITIONAL INSTRUCTION IS NOT A FAULT. Taleo's
                          // "If you are currently employed with this employer,
                          // please enter the text ..." held a finished Work
                          // Experience page as "Current Job" missing (Scripps).
                          if(/^if\s+(?:you|your|the|this)\b/i.test(text)) continue;
                          // A LEGEND IS NOT A FAULT: Amazon heads every step
                          // with "Required fields", ASX with "* Indicates a
                          // required field"; the finished Work Eligibility step
                          // stayed blocked on its own heading.
                          if(/^[*\s]*(?:(?:indicates|denotes|marks)\s+(?:a\s+)?)?required fields?\.?$|\b(?:indicates|denotes)\s+(?:a\s+)?required field|\brequired fields\s*\.?$/i.test(text)) continue;
                          // A message is short. Jabil's Polish terms paragraph
                          // ("Ten system oraz wymagane informacje ...", 2 kB in
                          // an aria-live region) said "wymagane" = required.
                          if(text.length>220) continue;
                          // A QUESTION'S OWN HEADING IS NOT ITS ERROR. Thales'
                          // "Please select one option: *" heads a ticked group;
                          // read as a message it blocked Submit under the
                          // form's first label. Messages do not end in ":"/"*"/"?".
                          // Lever ends its required question in "✱" (U+2731).
                          if(/[:?*✱＊]\s*$/.test(text) || /(^|[\s_-])label/i.test(String(el.className||''))) continue;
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
                          // ...nor a layout wrapper holding only that label
                          // (Eightfold grid row/col around "please select your
                          // first preference", Boston Scientific 2026-11-13).
                          { const lab=el.querySelector?.('label')||el.querySelector?.('legend'); const said=lab?clean(lab.innerText||lab.textContent||''):''; if(said && (said===text || !reqText.test(text.replace(said,' ')))) continue; }
                          // A SECTION'S INSTRUCTION IS NOT A FAULT. Oracle
                          // heads its address block with <legend> ... <p
                          // class="apply-flow-block__instructions">Please enter
                          // your home address.</p>; "please enter" made it a
                          // blank required field on a completed form.
                          // Greenhouse's question description ("Please enter
                          // your full address including ... postal/pin code")
                          // under Home Address blocked Zscaler's finished form.
                          if(el.closest?.('legend,h1,h2,h3,h4,h5,h6,[class*="instruction" i],[class*="description" i],[class*="help" i],[class*="hint" i],[id$="-description"],[id$="_help"],[class^="help-"]')) continue;
                          // ...nor the wrapper that holds only that description.
                          { const d=el.querySelector?.('[class*="description" i],[id$="-description"],[id$="_help"],[class^="help-"]'); if(d && clean(d.innerText||d.textContent||'')===text) continue; }
                          const decorated=el.closest?.(
                            '[class*="field" i],[class*="question" i],'
                            +'[class*="form-group" i],fieldset,div'
                          );
                          // The control that NAMES this message (aria-describedby)
                          // owns it: Avature's span.WizardFieldError matched
                          // [class*=field] itself, found no box inside and kept
                          // the stale "This field is required" of a filled e-mail
                          // and both passwords as blockers (UniCredit, 2026-11-11).
                          const described=el.id ? [...document.querySelectorAll('[aria-describedby]')]
                            .find(n=>String(n.getAttribute('aria-describedby')||'').split(/\s+/).includes(el.id)) : null;
                          const owner=(described && /^(input|textarea|select)$/i.test(described.tagName) ? described : null)
                            || decorated?.querySelector?.(
                            'input:not([type="hidden"]),textarea,select'
                          );
                          // A box's value is its constant ("true"/"on"); ticked is the
                          // answer. Recruitee keeps "This field is required" under a
                          // ticked agreement until the next submit re-validates.
                          if(owner && /^(checkbox|radio)$/i.test(owner.type||'')){
                            const boxes=[owner, ...(decorated?.querySelectorAll?.('input[type="checkbox"],input[type="radio"]')||[])];
                            if(boxes.some(x=>x.checked)) continue;
                          }else if(owner && clean(owner.value||'')) continue;
                          // An upload whose block lists the attached file is
                          // answered: Personio empties its input after each
                          // upload, and its "Bitte laden Sie Ihren Lebenslauf
                          // hoch ... erforderlich" instruction blocked Submit
                          // with Candidate_CV.pdf on screen (LeitWerk).
                          if(owner && owner.type==='file'
                             && /[^\s]+\.(?:[pP][dD][fF]|[dD][oO][cC][xX]?|[rR][tT][fF]|[oO][dD][tT])(?![a-z0-9])/.test(clean(decorated.innerText||''))) continue;
                          // ...and the instruction above the upload owns no
                          // control: its section holds the inputs and the files.
                          if(!owner && (a=>{for(let d=0;a&&d<3;d+=1,a=a.parentElement){
                               if(a.querySelector('input[type="file"]'))
                                 return /[^\s]+\.(?:[pP][dD][fF]|[dD][oO][cC][xX]?|[rR][tT][fF]|[oO][dD][tT])(?![a-z0-9])/.test(clean(a.innerText||''));}
                             return false;})(el.parentElement)) continue;
                          // react-select holds its answer beside the input
                          // (Greenhouse keeps "This field is required." under a
                          // chosen "No" until the submit re-validates).
                          const chosen=owner?.closest?.('[class*="value-container" i],[class*="valueContainer" i],.v-field__input')
                            ?.querySelector?.('[class*="single-value" i],[class*="singleValue" i],.ng-value-label,[class*="multi-value" i],[class*="multiValue" i],.v-autocomplete__selection,.v-select__selection,.v-combobox__selection,.ant-select-selection-item')
                            || (owner ? (n=>{for(let a=n?.parentElement,d=0;a&&d<4;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==n&&x.type!=='hidden'))break;const s=a.querySelector('[class*="single-value" i],[class*="singleValue" i],.ng-value-label');if(s)return s;}return null;})(owner) : null);
                          if(chosen && clean(chosen.innerText||chosen.textContent||'')) continue;
                          // A saved row the ATS itself marks broken (Oracle
                          // "Fields to fix: 1") has no control to own the text.
                          const explicit=/missing entry for required field\s*:|fields? to fix/i.test(text);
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
                      // "Candidate_CV.pdfRemove" (UniCredit): the chip's button is glued to the name.
                      // One character before the dot is enough: "[^\s]+" re-read a hidden
                      // box holding the whole CV as one 100 KB word from every letter
                      // and froze the tab for minutes (SilkRoad, 2026-12-25).
                      const fileNameRx=/[^\s]\.(?:[pP][dD][fF]|[dD][oO][cC][xX]?|[rR][tT][fF]|[oO][dD][tT])(?![a-z0-9])/;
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
                        // THE SLOT SAYS IT, NOT THE PAGE AROUND IT. Sanofi's
                        // step buttons, section cards and Next all read as a
                        // required resume: their 4th ancestor held both the
                        // optional "Autofill ... Resume" card and another
                        // question's "*". Only the control's own words and its
                        // closest short wrapper decide.
                        const own=clean(el.innerText||el.textContent||el.getAttribute('aria-label')||'');
                        if(own.length>200) continue;
                        // A LABEL OF ANOTHER CONTROL IS THAT CONTROL'S QUESTION.
                        // Cegeka (HubSpot): "...consent with us using your resume
                        // information for other vacancies *" labels a <select>;
                        // read as an empty CV slot, it blocked a form whose CV
                        // was attached (x2, 2026-11-07).
                        if(el.tagName==='LABEL'){
                          // Simple Job Board (Axiom): for="applicant_resume" names the
                          // input whose id is "applicant-resume" -- read by name and by
                          // the id with - and _ swapped, or the attached CV looked empty.
                          const f=el.htmlFor||'';
                          const target=el.control || (f ? (document.getElementById(f)
                            || document.getElementsByName(f)[0]
                            || document.getElementById(f.replace(/_/g,'-'))
                            || document.getElementById(f.replace(/-/g,'_'))) : null);
                          if(target && !(target.tagName==='INPUT' && target.type==='file')) continue;
                          if(target && target.files && target.files.length) continue;
                        }
                        // A PARENT THAT HOLDS THE PAGE'S TITLE IS THE PAGE.
                        // monday.com's "powered by" badge hangs off a short page
                        // reading "... upload your CV. First name *": the first
                        // step was refused for a CV a later step asks (2026-12-12).
                        const wrapText=el.parentElement?.querySelector('h1') ? '' : clean(el.parentElement?.innerText||'');
                        const near=own+' '+(wrapText.length<300 ? wrapText : '');
                        if(!resumeRx.test(near)) continue;
                        if(/\*/.test(near) || reqText.test(near)) problems.push('CV / Resume');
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
