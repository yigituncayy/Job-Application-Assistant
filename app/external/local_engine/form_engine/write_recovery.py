"""Repair failed writes and restore collateral changes to completed fields."""
from __future__ import annotations
import re

from .... import obs
from ..models import DetectedField
from ..utils import normalize_text
from playwright.sync_api import Locator
from .common import _FieldUnrecoverable
from .constants import FormEngineConstants


class WriteRecoveryMixin(FormEngineConstants):
    def _reassert_damaged_answers(self, current_key: str, *, fields: list[DetectedField] | None = None) -> int:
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
        # WHAT THE OPERATOR LEFT DURING A PAUSE IS THE ANSWER NOW.
        #
        # Receipts still hold what we wrote before the pause. Long View's
        # "Do you reside within 50km" was corrected Yes -> No by hand, and this
        # guard called the No damage and queued the field to be answered
        # again; a text box would have been written straight back. The first
        # pass after a resume adopts the live values instead of repairing them.
        adopt_live = bool(getattr(self, "_adopt_live_receipts", False))
        self._adopt_live_receipts = False
        completed = getattr(self, "_completed_operations", None)
        if not completed:
            return 0
        if fields is None:
            try:
                fields = self.extract_fields()
            except Exception:  # noqa: BLE001 - repair is best-effort
                return 0

        restored = 0
        for field in fields:
            key = self._operation_key(field)
            if key == current_key:
                continue
            # A control the operator filled during a pause is never "damaged".
            if key in getattr(self, "_manual_locked_operations", {}):
                if str(getattr(field, "value", "") or "").strip():
                    continue
                self._manual_locked_operations.pop(key, None)
            expected = completed.get(key)
            if not expected:
                continue
            live = str(getattr(field, "value", "") or "")
            if field.valid and not field.error and self._value_matches_expected(field, live, str(expected)):
                continue
            # "This field is required" under a control that holds our answer
            # is the page's stale message, not damage: Greenhouse keeps it
            # until submit, and the guard re-answered Yes with Yes.
            if (
                live.strip()
                and (
                    not str(field.error or "").strip()
                    or self._STALE_REQUIRED_RX.match(normalize_text(str(field.error or "")))
                )
                and self._value_matches_expected(field, live, str(expected))
            ):
                continue
            # THE VALUE IS OURS AND ONLY THE PAGE'S FLAG DISAGREES. ADP keeps
            # aria-invalid="true" on a textarea after a correct write; the
            # writer accepts that as stale (_live_field_matches), this guard
            # called it damage, dropped the receipt and every answer went to
            # the model a second time until the TPM limit ran out. Same verdict
            # as the writer: native validity decides.
            if not field.error and self._value_matches_expected(field, live, str(expected)):
                if self._guard_stale_invalid_ok.get(key) == str(expected):
                    continue
                try:
                    if self._live_field_matches(field, str(expected), settle=False):
                        self._guard_stale_invalid_ok[key] = str(expected)
                        continue
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_reassert_damaged_answers.stale_invalid")
            # A dial picker's value is not where its answer lives; see
            # _operation_already_accepted. Showing +90 is not damage.
            # By shape, not key: elevato's second intl-tel-input flag is the
            # same "Phone Number" label under another key.
            if (
                key == "phone:dial_country" or self._is_phone_dial_field_runtime(field)
            ) and self._dial_control_shows_home(field):
                continue
            kind = str(field.kind or "").casefold()
            # A LIST THAT HOLDS ONLY WHAT WE CHOSE IS NOT DAMAGED. Randstad's
            # selectize took "Devops Engineer" and "Application Support" of
            # the three positions asked for (the third was not offered); the
            # guard compared the page to the full answer every round, dropped
            # the receipt and re-ran the whole list -- 116 s and a lost chip.
            if "||" in str(expected) or getattr(field, "multiple", False):
                try:
                    target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
                    chips = self._multi_select_chips(target) if target.count() else []
                    wanted = [part for part in str(expected).split("||") if part.strip()]
                    if chips and all(any(self._chip_holds([chip], part) for part in wanted) for chip in chips):
                        continue
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_reassert_damaged_answers.multi")
            # A full-question-list re-render (SmartRecruiters' screening step
            # remounts every select the moment ANY one of them is answered)
            # blanks a neighbour's reported value for one tick. `fields` was
            # a snapshot taken mid-remount, and every non-text control below
            # it got called "damaged" and dropped, only to read back correct
            # the moment the ordered pass re-answered it -- burning a full
            # write+verify cycle on an already-correct field, once per write.
            # Re-read the live node directly before believing it, the same
            # way _settle_before_retype does before a retype.
            if kind not in self._TEXT_LIKE_KINDS and kind != "file":
                # The same snapshot value the live node already disproved last
                # time is how this widget reports itself, not fresh damage:
                # Greenhouse paid 150 ms + a read for it on every field.
                # An EMPTY snapshot is never memoized: a cleared widget reads
                # exactly like one whose value extraction cannot see.
                snapshot = (str(expected), live)
                if live.strip() and self._guard_snapshot_ok.get(key) == snapshot:
                    continue
                self.page.wait_for_timeout(150)
                fresh = self._live_control_state(field)
                fresh_value = str(fresh.get("value") or "")
                if fresh and self._value_matches_expected(field, fresh_value, str(expected)):
                    self._guard_snapshot_ok[key] = snapshot
                    continue
                if fresh_value.strip():
                    live = fresh_value

            # A password is never echoed into the console or the run log.
            # Siemens' "Password confirmation" box is type=text: the expected
            # value was printed in clear (2026-11-01). Mask both sides by name too.
            secret = kind == "password" or bool(re.search(r"(?i)pass ?word|passwort|mot de passe|contrase|parola|wachtwoord", str(field.label or "")))
            shown = "***" if secret else live[:24]
            expected_shown = "***" if secret else str(expected)[:24]
            # A file input never reports what we uploaded: the browser
            # exposes a basename, or nothing at all. Re-uploading the CV
            # because of that produced the observed endless
            #   [ANSWER-GUARD] CV or resume: deger bozulmustu (...)
            # loop. Uploads are tracked by _file_upload_receipts, which
            # is the path that actually knows a slot is filled.
            if kind == "file":
                continue
            # THE SAME NUMBER IN THE PAGE'S MASK IS NOT DAMAGE. Taleo wants
            # "530-123-4567"; the guard put the bare digits back, and the
            # page refused them ("does not match the pattern 999-999-9999").
            live_digits = re.sub(r"\D", "", live)
            if len(live_digits) >= 7 and live_digits == re.sub(r"\D", "", str(expected)) \
                    and re.fullmatch(r"[\d\s().+-]+", live.strip()):
                continue
            if self._answer_guard_repairs.get(key, 0) >= 1:
                continue
            # A ROW'S BOX BELONGS TO ITS RECORD, NOT TO A RECEIPT. Rows share
            # their labels, and a row opened or deleted above shifts which box
            # a receipt points at: NORTHWIND's dates were written back into the
            # Contoso row (EY, 2026-12-12). The row path corrects rows.
            if kind not in {"radio", "checkbox", "checkbox_group"}:
                try:
                    if self._repeat_row_answer(field, observe_only=True) is not None:
                        continue
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_reassert_damaged_answers.row")
                same = normalize_text(str(field.label or ""))
                if kind in self._TEXT_LIKE_KINDS and live.strip() and same and sum(
                    1 for other in fields if normalize_text(str(other.label or "")) == same
                ) > 1:
                    continue
            self._answer_guard_repairs[key] = self._answer_guard_repairs.get(key, 0) + 1
            if kind in self._TEXT_LIKE_KINDS:
                # A text box can be written back deterministically.
                # The box's limit applies to a write-back too: Kuehne+Nagel's
                # 199-character motivation box was fitted on the first write
                # and then restored here to the full 450 characters.
                try:
                    fitted = self._fit_to_max_length(field, str(expected))
                except Exception:  # noqa: BLE001
                    fitted = str(expected)
                if fitted != str(expected) and self._value_matches_expected(field, live, fitted):
                    continue
                if self._force_text_value(field, fitted):
                    restored += 1
                    print(
                        f"      [ANSWER-GUARD] {field.label[:46]}: değer bozulmuştu "
                        f"({shown!r}); geri yazıldı"
                    )
                    continue
            # A select/radio/combobox cannot be forced safely. Drop the receipt
            # so the ordered pass answers it again through its own widget path.
            self._guard_dropped_answers[key] = (kind, str(expected))
            completed.pop(key, None)
            self._deferred_operations.discard(key)
            print(
                f"      [ANSWER-GUARD] {field.label[:46]}: değer bozulmuştu "
                f"({shown!r} != {expected_shown!r}); yeniden cevaplanacak"
            )
            restored += 1
        return restored

    def _question_moved_on(self, field: DetectedField) -> bool:
        """A conversational form answers a choice by showing the next question.

        HeyJobs asks one Ja/Nein question at a time and replaces it the moment
        a row is clicked. The verifier then read the NEXT question's untouched
        control, called the answer uncommitted, retried the same click on a
        question nobody had asked yet and sent the model after "a corrected
        answer" -- five times for one question. The clicked question being
        gone, with another one standing in its place, is the commit.
        """
        label = normalize_text(str(field.label or ""))
        if len(label) < 8:
            return False
        try:
            live = self.extract_fields()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_question_moved_on")
            return False
        if not live or any(normalize_text(str(item.label or "")) == label for item in live):
            return False
        print(f"      [STEP-RECEIPT] {str(field.label)[:70]}: cevap alındı, form sonraki soruya geçti")
        obs.event("field.committed_by_advance", label=str(field.label or "")[:120], kind=str(field.kind or ""))
        self._invalidate_dom_generation("question replaced by the next one after its answer")
        return True

    def _force_text_value(self, field: DetectedField, value: str) -> bool:
        """Restore through browser input events, then check the site's state."""
        try:
            matches = self._scope.locator(f'[data-eaa-field="{field.key}"]')
            # Two controls under one key: writing .first is how Last name's
            # value went into First name. Not provably this field's box.
            if matches.count() != 1:
                return False
            target = matches.first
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

    def _clear_obvious_semantic_corruption(self) -> int:
        """Remove values that can only be the result of a cross-field mapping bug."""
        self._scope = self._select_scope()
        try:
            return int(self._scope.evaluate(r"""
                () => {
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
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
                  // A tick box's value is the option's id, not typed data: ALPLA's hear_about_social_media[linkedin] lost value="linkedin" here and the server refused the form.
                  for(const el of [...document.querySelectorAll('input:not([type=file]):not([type=hidden]):not([type=password]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]):not([type=range]):not([type=color]),textarea')].filter(visible)){
                    const value=String(el.value||'').trim();
                    if(!value) continue;
                    const parts=[];
                    let ownName='';
                    if(el.id){const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);if(l)ownName=l.innerText||'';}
                    ownName=ownName||el.getAttribute('aria-label')||el.getAttribute('placeholder')||'';
                    parts.push(ownName,el.name||'',el.id||'');
                    // A CONTROL THAT NAMES ITSELF IS NOT NAMED BY ITS NEIGHBOUR.
                    // SuccessFactors' City (label[for] "City") took the Email
                    // caption beside it by geometry; the e-mail rule then wiped
                    // "Istanbul" at the start of every pass and it was typed again.
                    if(!clean(ownName)){
                      const wrap=el.closest('label,fieldset,[role=group],[class*=field i],[class*=form-group i],div');
                      if(wrap&&controlCount(wrap)<=1){const l=wrap.querySelector('label,legend,[class*=label i]');if(l)parts.push(l.innerText||'');}
                      const geometric=geometricLabel(el);if(geometric)parts.push(geometric);
                    }
                    const hint=norm(parts.join(' '));
                    const low=norm(value);
                    let bad=false;
                    // A writing box whose question mentions a phone or an e-mail
                    // ("list three references (Name, Email, Phone)") holds prose.
                    const prose=el.tagName==='TEXTAREA';
                    if(/leave this field blank|do not fill this field|honeypot/.test(hint)) bad=true;
                    else if(!prose && (el.type==='email'||/\bemail\b/.test(hint)) && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) bad=true;
                    else if(!prose && /linkedin/.test(hint) && /url|profile|link|linkedin/.test(hint) && !/^https?:\/\//i.test(value)) bad=true;
                    else if(/(^|\b)(address|street address|address line 1)(\b|$)/.test(hint) && !/email address/.test(hint) && (/dear hiring manager|sincerely|kind regards/.test(low)||value.length>260)) bad=true;
                    else if(/cover letter|motivation letter|motivation statement|why (?:are|were) you interested|why (?:do|would) you want to join|interest in joining|why (?:are|were) you applying|why this role/.test(hint)
                      && /^(yes|no|true|false|evet|hayir|hayır|ja|nein|oui|non|si|sim|nee|nej)$/.test(low)) bad=true;
                    else if(/(^|\b)(first name|last name|surname|family name|full name|name)(\b|$)/.test(hint)
                      && (value.includes('@')||/dear hiring manager|sincerely/.test(low)||value.length>130
                        || /^(yes|no|true|false|evet|hayir|hayır)$/.test(low))) bad=true;
                    else if(!prose && /(^|\b)(phone|phone number|telephone|mobile|gsm)(\b|$)/.test(hint)
                      && (/[^\d\s()+\-./]/.test(value) || (value.match(/\+/g)||[]).length>1 || String(value).replace(/\D/g,'').length>15)) bad=true;
                    else if(/(^|\b)(address line 2|address 2|street|street address|city|state|province|postal|zip)(\b|$)/.test(hint)
                      && !/phone|mobile|telephone/.test(hint)
                      && /^\+?[\d\s()\-./]{9,}$/.test(value)
                      && String(value).replace(/\D/g,'').length>=9) bad=true;
                    // A CV parser put the surname in "Suffix" (Phenom, 2026-12-25).
                    else if(/^(name |generational )?suffix\b/.test(norm(ownName))
                      && !/^(jr|sr|junior|senior|i{1,3}|iv|v|vi|esq|ph\.?d|m\.?d|mba|cpa|n\/a|none)\.?$/.test(low)) bad=true;
                    if(bad){
                      // React keeps a plain .value assignment out of its state.
                      const proto=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
                      const set=Object.getOwnPropertyDescriptor(proto,'value')?.set;
                      if(set) set.call(el,''); else el.value='';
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

        # Anlamlı biçimde doğru mu? (Türkiye/Turkey, +90 530.. / +905300..)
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
                and not self._phone_country_unset_near(field, current)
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

    def _phone_country_unset_near(self, field: DetectedField, current: str) -> bool:
        """National digits beside a country picker that does not show Türkiye.

        jobylon (Cinia): the CV parser wrote "5301234566", the intl-tel-input
        flag said "Maata ei ole valittu / Virheellinen maakoodi"; equal digits
        read as "already correct", the picker was never set and the run looped.
        """
        if re.match(r"\s*(?:\+|00)", str(current or "")):
            return False
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return False
            return (self._phone_prefix_selector_present_near_target(target)
                    and not self._phone_country_verified_near_target(target))
        except Exception as exc:  # noqa: BLE001 - advisory only
            obs.swallowed(exc, "_phone_country_unset_near")
            return False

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

    def _wait_for_field_commit(self, field: DetectedField, answer: str) -> bool:
        """Observe delayed validation before spending another write attempt.

        Fast controls return on the first read. Slow controlled inputs receive
        up to 650ms additional settling; no full-form extraction or fill here.
        """
        for delay in (0, 100, 200, 350):
            self._check_cancelled()
            if delay:
                self.page.wait_for_timeout(delay)
                self._scope.evaluate(
                    "() => new Promise(resolve => { requestAnimationFrame(() => resolve(true)); setTimeout(() => resolve(true), 100); })"
                )
            if self._live_field_matches(field, answer):
                if delay:
                    obs.event("field.delayed_commit", kind=field.kind, field=field.key)
                return True
        return False

    def _fill_field_with_recovery(self, field: DetectedField, answer: str) -> None:
        """Attempt to fill+verify a field, retrying once with a fresh DOM read
        and a more conservative fallback strategy before giving up.

        This is the single choke point implementing "field error -> retry
        with alternative strategy -> if still impossible, mark appropriately"
        for the whole engine.
        """
        answer = self._fit_to_max_length(field, answer)
        last_exc: Exception | None = None
        start_url = str(getattr(self.page, "url", "") or "")
        # combobox/select en kırılgan tipler (sanal liste, typeahead); tel ile
        # aynı denemeyi hak ediyorlar.
        attempt_limit = 3 if field.kind in {"tel", "combobox", "select"} else 2
        self._search_verdict_keys.discard(str(field.key or ""))
        for attempt in range(attempt_limit):
            self._check_cancelled()
            try:
                target_field = field
                if attempt > 0:
                    # A failed blur or stale locator can follow a successful
                    # write. Observe it before refreshing/clearing the control.
                    if self._wait_for_field_commit(field, str(answer)):
                        return
                    # Re-read the field fresh: the DOM may have shifted, or a
                    # dependent control may have appeared/disappeared.
                    refreshed = self._verify_field(field)
                    # A list question is not re-found as a tick box (Maersk:
                    # Gender's retry landed on the privacy checkbox below it).
                    shapes = ({"select", "combobox", "radio", "multiselect"}, {"checkbox", "checkbox_group"})
                    if refreshed is not None and any(
                        field.kind in a and refreshed.kind in b for a, b in (shapes, shapes[::-1])
                    ):
                        refreshed = None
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
                # A PHONE COUNTRY IS VERIFIED BY WHAT IT SHOWS.
                #
                # These pickers are buttons: the country lives in a flag and a
                # dial code, never in .value or a selected option. The verifier
                # below therefore read value='' selected=[] and raised on a
                # control that visibly said +90 -- so the writer re-opened it
                # every pass and finally gave up on a field that was correct
                # before it started.
                if self._is_phone_dial_field_runtime(target_field):
                    if (
                        self._dial_control_shows_home(target_field)
                        or self._any_verified_home_phone_country()
                    ):
                        self._phone_country_ready = True
                        return

                # Native text/date/number controls update synchronously in most
                # ATS frameworks.  Verify quickly first; the second recovery
                # attempt retains a longer settle window for custom widgets.
                if attempt > 0:
                    settle_ms = 220
                elif target_field.kind in {"text", "email", "tel", "url", "password", "number", "date", "textarea"}:
                    # _fill_textual already waited two frames after the blur,
                    # and the first read below is followed by polling.
                    settle_ms = 0
                elif target_field.kind == "file":
                    settle_ms = 180
                else:
                    # The choice writers return on the widget's own commit.
                    settle_ms = 40
                if settle_ms:
                    self.page.wait_for_timeout(settle_ms)

                # FIRST verification source: the exact live control we just
                # changed. V46 incorrectly relied on a complete form re-extract
                # here, so a React wrapper rerender could report the old empty
                # value even while the browser visibly contained Zoe/email/etc.
                if self._wait_for_field_commit(target_field, str(answer)):
                    return

                if target_field.kind in {
                    "select", "combobox", "radio", "checkbox",
                    "checkbox_group", "number",
                }:
                    if target_field.kind in {"radio", "checkbox", "checkbox_group"} and (
                        self._question_moved_on(target_field)
                    ):
                        return
                    # A calendar's month box is furniture: the chosen DAY in its
                    # grid is the answer to the date question.
                    if target_field.kind in {"select", "combobox"} and self._is_calendar_part(
                        list(target_field.options or [])
                    ):
                        try:
                            grid = dict(self._scope.locator(
                                f'[data-eaa-field="{target_field.key}"]'
                            ).first.evaluate(self._CALENDAR_DAY_JS, 0) or {})
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "_fill_field_with_recovery.calendar")
                            grid = {}
                        if grid.get("status") == "already":
                            return
                    state = self._live_control_state(target_field)
                    # "Anadolu University" is not listed and "Other" was chosen
                    # (SpaceX/Cadence Greenhouse School): that row is the answer.
                    substitute = normalize_text(str(self._SUBSTITUTED_ROWS.get(
                        (normalize_text(target_field.label), normalize_text(str(answer)))) or ""))
                    if substitute and substitute in {
                        normalize_text(str(v)) for v in [state.get("value"), *list(state.get("selectedValues") or [])]
                    }:
                        return
                    # A CODE ANSWER IS ITS ROW: "PLN" committed as "zł Polish
                    # Złoty - PLN ×" (Avature chip + remove mark) and was
                    # retried three times, then handed to the models (Koch).
                    # HIS COUNTRY AND HIS NATIONALITY ARE ONE ANSWER: "Turkey"
                    # committed as "Turkish" (UniCredit Nationality, 2026-11-11).
                    from ..country_names import is_home_country
                    if is_home_country(str(answer)) and any(
                        is_home_country(str(v or "")) or re.search(r"(?i)\bt[uü]rk(?:ish|isch|ç|ce|iye)?\b", str(v or ""))
                        for v in [state.get("value"), *list(state.get("selectedValues") or [])]
                    ):
                        return
                    # A WORKDAY LISTBOX SHOWS ITS ANSWER ON THE BUTTON. Moneris'
                    # "country where you were born" is keyed to a hidden input
                    # holding a GUID; the button beside it said "Türkiye" and
                    # the field was retried until the job stopped (2026-11-25).
                    try:
                        shown_button = str(self._scope.locator(
                            f'[data-eaa-field="{target_field.key}"]'
                        ).first.evaluate(
                            "n => { const f = n.closest('[data-automation-id^=\"formField\"]');"
                            " const b = f && f.querySelector('button[aria-haspopup=\"listbox\"]');"
                            " return b ? b.innerText : ''; }"
                        ) or "").strip()
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_fill_field_with_recovery.listbox_button")
                        shown_button = ""
                    if shown_button and (
                        normalize_text(shown_button) == normalize_text(str(answer))
                        or (is_home_country(str(answer)) and is_home_country(shown_button))
                    ):
                        return
                    code = str(answer).strip()
                    if re.fullmatch(r"[A-Z]{3}", code) and any(
                        re.search(rf"(?<![A-Za-z]){code}(?![A-Za-z])", str(v or ""))
                        for v in [state.get("value"), *list(state.get("selectedValues") or [])]
                    ):
                        return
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
                if "kimligi degisti" in normalize_text(str(exc)):
                    # HeyJobs advances on a radio click. Replaying the old
                    # question cannot repair a control that now belongs to the
                    # next step; let the caller re-observe before asking AI.
                    raise _FieldUnrecoverable(str(exc)) from exc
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
                        and self._any_verified_home_phone_country()
                    ):
                        return
                # A CHOICE THAT TOOK THE QUESTION WITH IT. join.com shows the
                # next question the moment an option is picked: the control
                # "vanished" (or read "did not commit" on the next screen), two
                # more attempts found nothing to write, and a committed
                # "Immediately" / "B Nein" was reported as an unrecoverable
                # field -- 3-8 s per question.
                if field.kind in {
                    "radio", "checkbox", "checkbox_group", "select", "combobox",
                }:
                    # The last question's next screen (join's review) has no
                    # field at all, so "another question in its place" cannot be
                    # seen there; the page having moved is enough.
                    moved_page = str(getattr(self.page, "url", "") or "") != start_url
                    if moved_page and not self._relocate_field(field):
                        print(
                            f"      [STEP-RECEIPT] {str(field.label)[:70]}: cevap alındı, "
                            "sayfa sonraki adıma geçti"
                        )
                        obs.event("field.committed_by_advance", label=str(field.label or "")[:120],
                                  kind=str(field.kind or ""), reason="page_moved")
                        return
                    if stale and self._question_moved_on(field):
                        return
                # THE STEP CHANGED UNDER A TEXT BOX. Cpl still showed the old
                # page for a second after Continue; "First Name" was queued
                # again, the next step replaced it and a question nobody asks
                # any more stopped the form for 40 s, every run (2026-12-12).
                elif stale and field.kind != "file" and self._question_moved_on(field):
                    return
                # The widget searched every spelling and answered without the
                # row: another round types the same terms into the same list.
                if {str(field.key or ""), str(target_field.key or "")} & self._search_verdict_keys:
                    break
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
        # TWIN WIDGETS ARE TOLD APART BY THEIR QUESTION. Broadway Gaming's two
        # dropdowns share id="search_input" and name; the fingerprint match
        # took the GDPR box for "Are you a current resident in Romania?" and
        # the residency "No" was written into the consent (2026-11-06).
        if match is not None and normalize_text(str(match.label or "")) != normalize_text(str(field.label or "")):
            same = [item for item in refreshed
                    if item.kind == field.kind
                    and normalize_text(str(item.label or "")) == normalize_text(str(field.label or ""))]
            if len(same) == 1:
                match = same[0]
        if match is None:
            return None
        # THE SAME QUESTION HAS THE SAME SHAPE. Maersk's Workday re-rendered
        # after Nationality; "Please specify your Gender" (a list) was found
        # again as the privacy CHECKBOX below it, and "Male" was written there.
        choice_kinds = {"select", "combobox", "radio", "multiselect"}
        tick_kinds = {"checkbox", "checkbox_group"}
        if (field.kind in choice_kinds and match.kind in tick_kinds) or (
            field.kind in tick_kinds and match.kind in choice_kinds
        ):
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

    def _empty_stale_text(self, field: DetectedField) -> bool:
        """Blank means blank: take out the text an older draft left here.

        Atlanta's saved profile held an invented volunteering paragraph and an
        essay under "If Yes, Explain" of a No. Both were "left empty" for five
        rounds while the site refused them as too long (2026-12-25).
        """
        shown = str(field.value or "").strip()
        if field.required or field.kind not in {"text", "textarea"} or not shown \
                or re.fullmatch(r"(?i)\W*(?:n/?a|none|not applicable|entf[äa]llt|-+)\W*", shown):
            return False
        try:
            box = self.field_locator(field.key)
            box.fill("", timeout=2_000)
            box.press("Tab", timeout=1_000)
            self.page.wait_for_timeout(200)
            if str(box.input_value(timeout=1_000) or "").strip():
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_empty_stale_text")
            return False
        print(f"      [STALE-TEXT] {str(field.label or '')[:60]}: eski taslağın yazısı silindi")
        obs.event("field.stale_text_removed", label=str(field.label or "")[:120], chars=len(shown))
        return True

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
        # The DOM rescues (contact, free text) read the page, not this ledger:
        # the box carries the decision itself, or they fill it anyway.
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if target.count():
                target.evaluate("el => el.setAttribute('data-eaa-deliberate-blank', '1')", timeout=1500)
        except Exception as _obs_exc:  # noqa: BLE001 - advisory
            obs.swallowed(_obs_exc, "_mark_deliberate_blank.stamp")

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
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                  let labelled='';
                  if(el.id){
                    const l=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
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
