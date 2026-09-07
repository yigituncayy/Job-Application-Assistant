"""Writing a decided value into a control and proving it landed.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..models import DetectedField
from ..utils import canonical_country_option
from ..utils import find_option
from ..utils import normalize_text
from ..utils import semantically_equivalent
from dataclasses import replace
from pathlib import Path
from pathlib import PurePath
from playwright.sync_api import Locator
import re
from .common import (
    _EMPTY_SELECT_JS,
    _FieldUnrecoverable,
    _same_calendar_date,
)
from .constants import FormEngineConstants

from .phone import PhoneNumberMixin


class FieldWriterMixin(FormEngineConstants):
    """Writing a decided value into a control and proving it landed."""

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
            return PhoneNumberMixin._phone_value_matches_expected(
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
