"""Read and verify the live identity and value of a form control."""
from __future__ import annotations

from app import applicant

from .... import obs
from ..ai.semantic_base import is_bare_boolean
from ..models import DetectedField
from ..utils import canonical_country_option
from ..utils import checkbox_intent
from ..utils import find_option
from ..utils import normalize_text
from ..utils import semantically_equivalent
from dataclasses import replace
from pathlib import PurePath
import re
from .common import _parse_history_date, _same_amount, _same_calendar_date

#: A box that holds the applicant's name, by its own label.
_NAME_LABEL_RX = re.compile(
    r"\b(?:first|last|given|family|full|middle|preferred)\s*name\b|\bsurname\b|\bvorname\b"
    r"|\bnachname\b|\bprenom\b|\bpr[ée]nom\b|\bnombre\b|\bapellidos?\b|\bnome\b|\bcognome\b"
    r"|\bvoornaam\b|\bachternaam\b|\bimi[eę]\b|\bnazwisko\b|^\s*\*?\s*(?:ad[ıi]?|soyad[ıi]?|name)\s*\*?:?\s*$",
    re.I,
)
from .constants import FormEngineConstants
from .phone import PhoneNumberMixin


class FieldStateMixin(FormEngineConstants):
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
        # ADP's phone types are Cell / Home / Work: "Cell" is the answer "Mobile".
        if field.kind in {"combobox", "select", "radio"} and {normalize_text(current), normalize_text(expected)} <= {
                "mobile", "cell", "cellular", "cell phone", "mobile phone"} and current and expected:
            return True
        # "Citizen (Türkiye)" is the answer "Turkey" in the tenant's own words; the
        # guard called it damage and wrote it again until the job stopped (Magnum).
        # A long consent row is read back cut short (MSD, 330 characters).
        if field.kind in {"combobox", "select"} and min(len(current), len(expected)) >= 150:
            one, two = " ".join(current.casefold().split()), " ".join(expected.casefold().split())
            if one.startswith(two) or two.startswith(one):
                return True
        if current and expected and field.kind in {"combobox", "select", "text"}:
            from ..country_names import is_home_country

            # The row may name the country in any language: Thermo Fisher's list
            # offers "Turchia", chosen correctly and then refused as not "Turkey"
            # until the job stopped (2 jobs, 2026-12-21).
            if is_home_country(expected) and (
                is_home_country(current)
                or applicant.citizenship().mentioned_in(current)
            ):
                return True
        substitute = FormEngineConstants._SUBSTITUTED_ROWS.get(
            (normalize_text(field.label), normalize_text(expected)))
        if substitute and current and normalize_text(current) == normalize_text(substitute):
            return True
        # AN EMPTY TICK BOX IS A "NO". An unchecked checkbox reads '', so the
        # answer guard called Diehl's "Ich bin bereits bei der Diehl-Gruppe
        # tätig." damaged after every write and answered it again.
        if field.kind == "checkbox" and not current and checkbox_intent(expected) is False:
            return True
        if not current or not expected:
            return False
        # A ROW THE TENANT SUFFIXES WITH ITS COUNTRY IS THE SAME ROW. Moneris
        # (Workday, Canada) shows "White" as "White (Canada)"; the guard called
        # it damage and re-answered it in a loop (2026-11-25).
        if field.kind in {"combobox", "select", "radio", "multiselect", "multi_select"}:
            bare = re.sub(r"\s*\([^()]{2,40}\)\s*$", "", current).strip()
            if bare and bare != current and normalize_text(bare) == normalize_text(expected):
                return True

        # A MONTH RECORD IS THE WHOLE MONTH. The profile holds "May 2026"; the
        # engine writes 01/05/2026 and SuccessFactors' CV parser had typed
        # 31/05/2026. Read as damage, the three identical "End Date" boxes of
        # Swiss Re's history were rewritten across rows (2026-11-12).
        def _ymd(text: str):
            m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", text)
            if m:
                return int(m.group(3)), int(m.group(2)), int(m.group(1))
            m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
            if m:
                return int(m.group(1)), int(m.group(2)), int(m.group(3))
            return None
        # THE SITE DROPS THE ZEROS: Cornerstone (UIC) shows "04/01/2025" as
        # "4/1/2025", and the record itself says "April 2025". Read as a write
        # that reverted, every job date was typed twice (2026-12-25).
        shown = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", current)
        if shown:
            a, b, year = (int(x) for x in shown.groups())
            same = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", expected)
            if same and (a, b, year) == tuple(int(x) for x in same.groups()):
                return True
            named = re.fullmatch(r"([a-z]{3,9}) (\d{4})", expected.casefold())
            if named and int(named.group(2)) == year:
                month = next((i for i, m in enumerate((
                    "january", "february", "march", "april", "may", "june", "july", "august",
                    "september", "october", "november", "december"), 1) if m.startswith(named.group(1))), 0)
                if month and 1 in (a, b) and month in (a, b) and (month != 1 or a == b):
                    return True
        cur_d, exp_d = _ymd(current), _ymd(expected)
        if cur_d and exp_d and exp_d[2] == 1 and cur_d[:2] == exp_d[:2]:
            return True

        # A NORTH-AMERICAN PHONE MASK IN A PLAIN TEXT BOX. fxinnovation
        # (Ateko) shows "5301234566" as "(530) 123-4567" and takes nothing
        # longer; read as a failed write, every retry cut a "+90" (2026-12-20).
        if field.kind == "text" and re.fullmatch(r"\(\d{3}\) \d{3}-\d{4}", current):
            want = re.sub(r"\D", "", expected)
            if applicant.is_international(want):
                want = want[len(applicant.dial()):]
            if want.lstrip("0") == re.sub(r"\D", "", current):
                return True

        # A NUMBER MASK KEEPS THE FIGURE. Workable's salary box turns "3650
        # EUR gross per month" into "3,650"; read as a failed write, FP
        # Markets looped on it (2026-11-21). The box holding exactly the
        # answer's first figure is the answer.
        if field.kind in {"text", "number"} and re.fullmatch(r"[\d.,\s' ]+", current):
            first = re.search(r"\d[\d.,\s' ]*", expected)
            digits = lambda s: re.sub(r"[^\d]", "", s)
            if first and digits(current) and digits(current) == digits(first.group(0).strip()):
                return True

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
            # A MULTI-SELECT ANSWER IS A SET. Every wanted part must be one of
            # the chips; one chip never stands for "A||B".
            if field.kind != "checkbox_group" and (
                getattr(field, "multiple", False) or "||" in expected
            ):
                wanted = [x.strip() for x in expected.split("||") if x.strip()]
                have = [x.strip() for x in current.split("||") if x.strip()]
                single = replace(field, multiple=False)
                return bool(wanted) and all(
                    any(FieldStateMixin._value_matches_expected(single, got, item) for got in have)
                    for item in wanted
                )
            # A TICK LIST IS THE SET IT SHOWS: extra ticked rows are not the
            # answer (Qonto: five visa rows ticked read as "already correct").
            if (
                field.kind == "checkbox_group" and "||" in current and "||" not in expected
                and any(normalize_text(str(o)) == normalize_text(expected) for o in (field.options or []))
            ):
                return False
            if semantically_equivalent(current, expected):
                return True
            # "The applicant/them/their" is the row for "The applicant/Him" (Malwarebytes, Rippling).
            if "/" in current and "/" in expected:
                want_parts = {normalize_text(x) for x in expected.split("/") if x.strip()}
                have_parts = {normalize_text(x) for x in current.split("/") if x.strip()}
                if want_parts and want_parts <= have_parts:
                    return True
            if field.options:
                have = find_option(current, field.options)
                want = find_option(expected, field.options)
                if have is not None and want is not None:
                    return normalize_text(have) == normalize_text(want)
            else:
                # THE ROW THAT SAYS THE ANSWER IS THE ANSWER. With no option
                # list (SmartRecruiters' shadow select) the writer picked
                # "Start Immediately" for the policy's "Immediately"; demanding
                # the exact word failed a correct choice and the run sat on
                # that question for 50 min. Every word of the answer must be a
                # whole word of the row ("Male" is not in "Female", "1 month"
                # is not "3 months"), and a bare Yes/No never widens this way.
                want_words = normalize_text(expected).split()
                have_words = set(normalize_text(current).split())
                negators = {"not", "no", "non", "never", "nicht", "kein", "keine", "nie", "niet", "degil"}
                if (
                    want_words
                    and not is_bare_boolean(expected)
                    and all(word in have_words for word in want_words)
                    and not ((have_words & negators) - set(want_words))
                ):
                    return True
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
            # A NAME KEEPS ITS LETTERS. normalize_text folds "Zoë" into
            # "zoe", so a CV parser's spelling passed for the profile's
            # "Zoe" and was never rewritten; some portals reject the ğ.
            # Case may differ (a widget that upper-cases), letters may not.
            if field.kind == "text" and _NAME_LABEL_RX.search(str(field.label or "")):
                return (
                    re.sub(r"\s+", " ", current).casefold()
                    == re.sub(r"\s+", " ", expected).casefold()
                )
            if normalize_text(current) == normalize_text(expected):
                return True
            # A date control writes the day back in its own format.
            if field.kind == "date" and _same_calendar_date(current, expected):
                return True
            # ...so does a text box that took an ISO date in its own mask
            # ("11 Oct 2026" for 2026-10-11, SuccessFactors UI5).
            if field.kind == "text" and re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", expected) and (
                _same_calendar_date(current, expected)
            ):
                return True
            # ...and an amount box writes the number back in its own locale.
            if field.kind == "text" and _same_amount(current, expected):
                return True
            if field.kind in {"text", "date"} and re.search(r"[A-Za-z]{3}", current):
                # A month picker shows "January 2020" for the record's
                # 01/01/2020: same month, and the box holds no day.
                have, want = _parse_history_date(current), _parse_history_date(expected)
                if have and want and not have[2] and have[:2] == want[:2] and have[1]:
                    return True
            # Ülke/dil/evet-hayır eşdeğerleri her tipte geçerli olmalı.
            if semantically_equivalent(current, expected):
                return True
            expected_country = canonical_country_option(expected)
            if expected_country and expected_country == canonical_country_option(current):
                return True
            # Widget seçilen değeri "Türkiye (+90)" gibi süsleyebilir.
            # DİKKAT: düz substring kabulü "Zoe" -> "Zoe Sample Ozdemir"
            # eşleşmesine izin verirdi ve Ad alanına Tam Ad yazılmasını
            # yakalayan korumayı yok ederdi. Bu yüzden yalnızca ARTAKALANDA
            # HARF YOKSA kabul edilir: "(+90)" süstür, "Sample Ozdemir" değil.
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
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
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
                      +'[class*="multiValue" i],[class*="selection-item" i],'
                      +'[class*="multi-select-pill" i] [class*="label" i],[class*="multi-select-pill__value-text" i]';
                    // SmartRecruiters <spl-multiselect-autocomplete>: the input
                    // and its chips (spl-tag .c-spl-tag-label) sit in shadow
                    // roots; read as empty, Bosch's answered question was
                    // "restored" until the job stopped (2026-11-10).
                    for(let n=el,i=0;n&&i<12;i++){
                      if(/^spl-multiselect/i.test(String(n.tagName||''))){
                        const chips=[];
                        const walk=(r,d)=>{ if(!r||d>6) return; for(const c of r.querySelectorAll('*')){
                          if(/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(c.className||''))){const t=clean(c.textContent); if(t&&!chips.includes(t)) chips.push(t);}
                          if(c.shadowRoot) walk(c.shadowRoot,d+1);} };
                        walk(n.shadowRoot,0);
                        if(chips.length) return chips.join('||');
                        break;
                      }
                      n=n.parentElement||(n.getRootNode&&n.getRootNode().host)||null;
                    }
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
                  let groupText='';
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
                            document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`)?.innerText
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
                      const esc=(window.__eaaEsc||CSS.escape)(node.name);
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
                    // A CKEditor textarea is hidden; the editor holds the text.
                    const cke = tag==='textarea' && node.id && window.CKEDITOR?.instances?.[node.id];
                    const qlEd = tag==='textarea' && node.parentElement?.querySelector?.('.ql-editor[contenteditable="true"]');
                    // A CHECKBOX GROUP KEYED ON ITS FIELDSET (Teamtailor: a
                    // menu of menuitemcheckbox rows over hidden checkboxes)
                    // answers with its ticked rows; read as '' every write
                    // "reverted" and the group was left for the gate.
                    if(tag==='fieldset' || role==='group'){
                      const ticked=[...node.querySelectorAll('[role="menuitemcheckbox"][aria-checked="true"],[role="checkbox"][aria-checked="true"]')]
                        .map(el=>{
                          // The box itself may hold only its tick icon; its words are the label's.
                          const bare=n=>{ if(!n) return ''; if(!n.querySelector('svg')) return clean(n.innerText||n.textContent||'');
                            const c=n.cloneNode(true); c.querySelectorAll('svg').forEach(x=>x.remove()); return clean(c.textContent||''); };
                          return bare(el)||bare(el.closest('label'));
                        }).filter(Boolean);
                      if(!ticked.length){
                        for(const box of node.querySelectorAll('input[type="checkbox"]:checked')){
                          const lab=box.id ? document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(box.id)}"]`) : box.closest('label');
                          const t=clean(lab?.innerText||lab?.textContent||'');
                          if(t) ticked.push(t);
                        }
                      }
                      if(ticked.length) groupText=ticked.join('||');
                    }
                    let ckeText='';
                    if(cke){
                      const box=document.createElement('div'); box.innerHTML=String(cke.getData()||'');
                      ckeText=clean(box.textContent||'');
                    }
                    if(!cke && qlEd) ckeText=clean(qlEd.innerText||qlEd.textContent||'');
                    // A div[role=button][aria-haspopup] select (Hibob) shows its
                    // choice as its own text, exactly like a <button>.
                    const buttonLike = tag==='button' || node.hasAttribute?.('data-eaa-shadow-select')  // ADP
                      || (role==='button' && /^(true|listbox|menu|tree|dialog|grid)$/.test(node.getAttribute?.('aria-haspopup')||''));
                    const listLike = role==='combobox'
                      || node.getAttribute?.('aria-haspopup')==='listbox'
                      || buttonLike;
                    // V99: same opaque-value rule as selectedValueFor(). A
                    // Workday <button value=GUID>Turkiye</button> must read as
                    // "Turkiye", otherwise the value we just committed cannot
                    // be verified and the field is answered repeatedly.
                    const rawValue=clean(node.value);
                    const opaqueValue=/^[0-9a-f]{16,}$/i.test(rawValue)
                      || /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(rawValue);
                    let displayText=clean(node.innerText||node.textContent||'');
                    // A text the widget itself classes as placeholder ("None").
                    const hinted=displayText && node.tagName!=='INPUT'
                      && [...node.querySelectorAll('[class*="placeholder" i]')].some(x=>clean(x.textContent)===displayText);
                    if(hinted) displayText='';
                    const preferDisplay=(buttonLike||opaqueValue)&&displayText;
                    value=clean(
                      groupText || ckeText
                      || (preferDisplay ? displayText : '')
                      || node.value
                      || node.getAttribute?.('aria-valuetext')
                      || node.getAttribute?.('data-value')
                      || (listLike && !hinted ? (node.innerText||node.textContent||'') : '')
                      || (node.isContentEditable ? node.innerText : '')
                      || ''
                    );
                    if(!value) value=committedChip(node);
                    // multiselect-react-dropdown keeps its choice as a chip beside
                    // the (disabled, empty) search box: read as "", the commit of
                    // Broadway's residency "No" was retried into the GDPR box.
                    {
                      const rm=node.closest?.('.multiSelectContainer,.multiselect-container');
                      if(rm && !clean(value)){
                        const chips=[...rm.querySelectorAll('.chip')].map(c=>clean(c.innerText||c.textContent||'')).filter(Boolean);
                        if(chips.length) value=chips.join('||');
                      }
                    }
                    // A FLAG IS THE DIAL PICKER'S ANSWER. vue-tel-input (Proximus)
                    // shows only <span class="vti__flag tr"> and a "▼": the value
                    // read "▼", Türkiye was rewritten seven times (2026-11-05).
                    // The country is the flag's ISO class, named in English.
                    if(!/[\p{L}\p{N}]/u.test(value||'')){
                      const flag=node.querySelector?.('[class*="flag" i]');
                      const iso=[...String(flag?.className||'').matchAll(/(?:^|[\s_-])(?:iti__|fi-|flag-icon-|flag-)?([a-z]{2})(?=\s|$)/gi)]
                        .map(m=>m[1]).find(c=>!/^(fi|ss)$/i.test(c));
                      if(iso){
                        try{ value=new Intl.DisplayNames(['en'],{type:'region'}).of(iso.toUpperCase())||value; }catch(_e){}
                      }
                    }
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
                        // A highlighted row the list calls unselected is not the value (emply).
                        if(active && active.getAttribute('aria-selected')!=='false')
                          selectedText=clean(active?.innerText||active?.textContent||'');
                      }
                      // A NON-INPUT COMBOBOX SHOWS ITS CHOICE AS ITS OWN TEXT.
                      // emply's eui-dropdown: <div role=combobox><div role=textbox
                      // class="dropdown_title not_empty"> No </div></div>.
                      if(!selectedText && !/^(INPUT|SELECT|TEXTAREA)$/.test(node.tagName||'')
                         && (node.getAttribute?.('role')||'')==='combobox'){
                        const title=node.querySelector?.('[role="textbox"],[class*="title" i],[class*="selected" i],[class*="value" i]');
                        const own=clean((title||node).innerText||'');
                        if(own && !/^(select|choose|please|--)/i.test(own) && !node.querySelector?.('[class*="empty" i][role="textbox"]')) selectedText=own;
                      }
                      if(selectedText) value=selectedText;

                      // Some frameworks render the chosen display in a sibling
                      // value node (Workday promptInput, React single-value, ...).
                      if(!value){
                        // react-select: the chosen value is the input's uncle
                        // (value-container), not inside its nearest div.
                        const wrap=node.closest?.('[class*="value-container" i],[class*="valueContainer" i]')
                          || (n=>{for(let a=n?.parentElement,d=0;a&&d<4;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==n&&x.type!=='hidden'))break;const s=a.querySelector('[class*="single-value" i],[class*="singleValue" i],.ng-value-label');if(s)return s;}return null;})(node)?.parentElement
                          || node.closest?.(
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
                          // A neighbouring react-select's value (Bending Spoons).
                          const ownerBox=candidate.closest?.('[class*="value-container" i],[class*="valueContainer" i],[class*="-control" i]');
                          if(ownerBox && !ownerBox.contains(node)) continue;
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
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      if(lab) return clean(lab.innerText||lab.textContent||'');
                    }
                    // A wrapping <label> names it too, and so does
                    // aria-labelledby. Only the label[for] lookup was tried.
                    const own=el.closest?.('label');
                    if(own){
                      // An icon's fallback text is not the option (Workable's
                      // tick: <svg>SVGs not supported by this browser.</svg>).
                      let wrapped=clean(own.innerText||own.textContent||'');
                      if(own.querySelector('svg')){
                        const bare=own.cloneNode(true);
                        bare.querySelectorAll('svg').forEach(x=>x.remove());
                        wrapped=clean(bare.textContent||'')||wrapped;
                      }
                      if(wrapped) return wrapped;
                    }
                    const by=clean(el.getAttribute?.('aria-labelledby'));
                    if(by){
                      const groupIds=new Set((el.closest?.('[role="radiogroup"],fieldset')?.getAttribute('aria-labelledby')||'').split(/\s+/).filter(Boolean));
                      const ids=by.split(/\s+/);
                      const named=ids.filter(id=>!(ids.length>1 && groupIds.has(id))).map(id=>document.getElementById(id))
                        .filter(n=>n&&!n.matches('[role="alert"],[slot="alert"],[id$="-error"]')).map(n=>clean(n.innerText||n.textContent||''))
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
                    // Radix/shadcn bubble input: an unlabeled hidden native
                    // radio/checkbox speaks through the role=radio button
                    // beside it (extract_fields.js optionText).
                    if(el.matches?.('input[type="radio"],input[type="checkbox"]')){
                      const rx='[role="radio"],[role="checkbox"],[role="switch"]';
                      const prev=el.previousElementSibling;
                      const sibs=[...(el.parentElement?.querySelectorAll(rx)||[])];
                      const twin=prev?.matches?.(rx)?prev:(sibs.length===1?sibs[0]:null);
                      if(twin&&twin!==el){
                        const said=optionText(twin);
                        if(said&&said!==clean(twin.getAttribute('value'))) return said;
                      }
                    }
                    if(el.shadowRoot&&window.__EAA?.deepTextOf){  // ADP's sdf-radio-button
                      const drawn=clean(window.__EAA.deepTextOf(el,200));
                      if(drawn) return drawn;
                    }
                    const beside=window.__EAA?.besideText?.(el)||'';
                    if(beside) return beside;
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
                  if(groupText) groupText.split('||').forEach(push);
                  // SAP UI5 sap.m.Select: the selection lives in the control
                  // (Schwarz third-State "Yes" written, read back selected=[]).
                  try{
                    const host=node.closest?.('.sapMSlt');
                    const ctl=host && window.sap?.ui?.getCore?.()?.byId?.(host.id);
                    const it=ctl && ctl.getSelectedItem && ctl.getSelectedItem();
                    if(it && String(it.getText()||'').trim()) push(it.getText());
                  }catch(_){}
                  // multiselect-react-dropdown: its chips ARE the selection.
                  {
                    const rm=node.closest?.('.multiSelectContainer,.multiselect-container');
                    if(rm) [...rm.querySelectorAll('.chip')].forEach(c=>push(c.innerText||c.textContent||''));
                  }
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
                    const esc=(window.__eaaEsc||CSS.escape)(key);
                    const sel=`[data-eaa-checkbox-group="${esc}"],`
                      +`[data-eaa-choice-group="${esc}"],`
                      +`[data-eaa-radio-group="${esc}"]`;
                    const found=[...document.querySelectorAll(sel)];
                    // Members inside shadow roots (UI5 ui5-radio-button on
                    // SuccessFactors): a checked option read as "nothing".
                    if(!found.length){
                      const walk=root=>root.querySelectorAll('*').forEach(e=>{
                        if(e.shadowRoot){ e.shadowRoot.querySelectorAll(sel).forEach(x=>found.push(x)); walk(e.shadowRoot); }
                      });
                      walk(document);
                    }
                    return found;
                  };
                  const menuTwin=control=>{
                const q = control.closest?.('fieldset,.question,[role="group"]');
                  const v = control.getAttribute?.('value');
                  return (q && v) ? q.querySelector(`[role="menuitemcheckbox"][data-value="${(window.__eaaEsc||CSS.escape)(v)}"],[role="menuitemradio"][data-value="${(window.__eaaEsc||CSS.escape)(v)}"]`) : null;
                  };
                  // GoHire: the state is a class token on an indicator inside
                  // the option ("...-checkbox-checked" / "-unchecked").
                  const CLASS_STATE_RX=/(checkbox|radio)[-_]?(un)?(checked|selected)$/i;
                  const classOn=el=>{
                    for(const n of [el,...(el.querySelectorAll?.('[class]')||[])]){
                      const t=[...(n.classList||[])].find(x=>CLASS_STATE_RX.test(x));
                      if(t) return !CLASS_STATE_RX.exec(t)[2];
                    }
                    return false;
                  };
                  const memberOn=el=>el.matches?.('input')
                    ? (menuTwin(el) ? menuTwin(el).getAttribute('aria-checked')==='true' : Boolean(el.checked))
                    : el.getAttribute?.('aria-checked')==='true'
                      ||el.getAttribute?.('aria-pressed')==='true'
                      ||el.getAttribute?.('data-state')==='checked'
                      ||classOn(el);
                  if((kind==='checkbox_group'||kind==='radio') && groupKey
                     && groupMembers(groupKey).length){
                    groupMembers(groupKey).forEach(el=>{
                      if(memberOn(el)) push(optionText(el));
                    });
                  }else if(tag==='select'){
                    [...(node.selectedOptions||[])].forEach(opt=>push(opt.text||opt.value));
                  }else if(type==='radio'){
                    if(node.name){
                      const checked=document.querySelector(`input[type="radio"][name="${(window.__eaaEsc||CSS.escape)(node.name)}"]:checked`);
                      if(checked) push(optionText(checked));
                    }else if(node.checked){ push(optionText(node)); }
                  }else if(type==='checkbox'){
                    const rx='[role="checkbox"],[role="switch"]';
                    const prev=node.previousElementSibling;
                    const sibs=[...(node.parentElement?.querySelectorAll(rx)||[])];
                    const twin=prev?.matches?.(rx)?prev:(sibs.length===1?sibs[0]:null);
                    if(twin ? twin.getAttribute('aria-checked')==='true' : node.checked) push('Yes');
                  }else if(role==='checkbox'||role==='switch'){
                    // Radix draws the box as button[role=checkbox]; its state is
                    // aria-checked/data-state, its value attribute is always "on".
                    if(node.getAttribute('aria-checked')==='true'||node.getAttribute('data-state')==='checked') push('Yes');
                  }else if(kind==='combobox' || role==='combobox' || node.getAttribute?.('aria-haspopup')==='listbox'){
                    const ownedIds=clean(`${node.getAttribute?.('aria-controls')||''} ${node.getAttribute?.('aria-owns')||''}`).split(' ').filter(Boolean);
                    const roots=ownedIds.map(id=>document.getElementById(id)).filter(Boolean);
                    let owner=node, climbed=null;
                    // A value inside ANOTHER control's wrapper is not ours:
                    // Lindner's Anrede climbed to a row that also held the
                    // phone's dial picker and read ['Herr', 'Germany +49'].
                    const foreign=el=>{
                      for(let p=el;p&&!p.contains(node);p=p.parentElement){
                        const c=p.querySelector?.('[role="combobox"],select,input:not([type="hidden"])');
                        if(c&&c!==node) return true;
                      }
                      return false;
                    };
                    for(let depth=0;owner&&depth<5;depth++,owner=owner.parentElement){
                      const explicit=owner.querySelector?.(
                        '[class*="single-value" i],[class*="singleValue" i],.ng-value-label,'
                        +'[data-testid*="single-value" i],[class*="multi-value" i],'
                        +'[class*="multiValue" i],[data-testid*="multi-value" i],'
                        +'[aria-selected="true"],[data-selected="true"],'
                        +'[data-state="selected"],[data-state="checked"]'
                      );
                      // A ticked consent box beside the picker is not its value
                      // (Manatal: Currency read back as ['EUREuro', 'on']).
                      if(explicit && !explicit.matches('[role="checkbox"],[role="switch"],input')){ roots.push(owner); climbed=owner; break; }
                    }
                    // SELECT2/CHOSEN MIRROR A HIDDEN NATIVE <select>, AND THAT
                    // SELECT IS THE ANSWER. Michael Page's Anrede showed "Herr"
                    // in .select2-selection__rendered with no aria-selected
                    // anywhere, so every coverage pass called it unanswered.
                    const mirror=(el=>{const hidden=s=>{const cs=getComputedStyle(s),r=s.getBoundingClientRect();return cs.display==='none'||cs.visibility==='hidden'||r.width<3||r.height<3||/select2-hidden-accessible|bs-select-hidden/.test(s.className||'');};const known=el?.closest?.('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');const host=known||el?.parentElement;if(!host)return null;const r=host.querySelector?.('[id^="select2-"][id$="-container"]');const byId=r?document.getElementById(r.id.replace(/^select2-/,'').replace(/-container$/,'')):null;if(byId?.tagName==='SELECT')return byId;if(/_chosen$/.test(host.id||'')){const c=document.getElementById(host.id.replace(/_chosen$/,''));if(c?.tagName==='SELECT')return c;}const inner=host.querySelector?.('select');if(inner&&inner!==el&&hidden(inner))return inner;let p=host.previousElementSibling;for(let i=0;p&&i<3;i++,p=p.previousElementSibling){if(p.tagName==='SELECT'&&(known||hidden(p)))return p;}const cell=host.parentElement;const marked=cell?[...cell.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]')]:[];return marked.length===1?marked[0]:null;})(node);
                    if(mirror){
                      [...(mirror.selectedOptions||[])].forEach(opt=>{
                        if(clean(opt.value)) push(opt.text||opt.value);
                      });
                    }
                    for(const root of roots){
                      root.querySelectorAll?.(
                        '[aria-selected="true"],[data-selected="true"],'
                        +'[data-state="selected"],[data-state="checked"],'
                        +'[class*="single-value" i],[class*="singleValue" i],.ng-value-label,'
                        +'[data-testid*="single-value" i],[class*="multi-value" i],'
                        +'[class*="multiValue" i],[data-testid*="multi-value" i]'
                      ).forEach(el=>{
                        if(el.closest?.('[role="option"]') && el.getAttribute?.('aria-selected')!=='true') return;
                        if(root===climbed && foreign(el)) return;
                        // A value display says its own text. optionText climbs to
                        // the enclosing <label>: Paylocity's country read
                        // "Country Turkey" and never matched "Turkey".
                        const display=el.matches?.('[class*="single-value" i],[class*="singleValue" i],.ng-value-label,'
                          +'[data-testid*="single-value" i],[class*="multi-value" i],[class*="multiValue" i]');
                        push(display ? clean(el.innerText||el.textContent||'') : optionText(el));
                      });
                    }
                  }

                  const explicitValue=clean(
                    node.getAttribute?.('aria-valuetext')
                    ||node.getAttribute?.('data-value')
                    ||node.getAttribute?.('data-selected-value')
                    // A flag-only picker button names its country in title
                    // (react-international-phone: title="Turkey"); read
                    // empty, Türkiye was picked again and wiped the number.
                    ||(role==='combobox' && tag==='button' && !clean(node.innerText)
                       ? node.getAttribute?.('title') : '')
                    ||''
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
                  // A web component keeps its answer as an option id
                  // (_HOST_OPTION_VALUES_JS, constants.py).
                  (""" + self._HOST_OPTION_VALUES_JS + r""")(node).forEach(push);
                  const multiple=Boolean(node.multiple)
                    ||node.getAttribute?.('aria-multiselectable')==='true'
                    ||selectedValues.length>1;
                  // A CLOSED TYPEAHEAD HAS COMMITTED WHAT IT SHOWS.
                  //
                  // SmartRecruiters' City search is an <input role="combobox">
                  // that keeps no aria-activedescendant once its list closes,
                  // so "committed" was false for a box visibly holding the
                  // suggestion the run had picked -- and the coverage gate
                  // named City unanswered on a finished form, every pass.
                  // An OPEN list still proves nothing: the choice is not made
                  // until the list is closed, which is exactly the state this
                  // adds. What was committed still has to match the answer;
                  // this only stops the check from being skipped.
                  const closedTypeahead=(tag==='input'||tag==='textarea')
                    && role==='combobox' && Boolean(value)
                    && node.getAttribute?.('aria-expanded')!=='true';
                  // A CLOSED SELECT ELEMENT SHOWS ITS CHOICE. Angular Material's
                  // <mat-select role=combobox> paints the chosen row in its own
                  // value text; Sanofi's Gender/Degree read uncommitted on every
                  // pass and the coverage gate stopped a finished page.
                  const closedSelectElement=tag.includes('select') && tag!=='select'
                    && role==='combobox' && Boolean(value)
                    && node.getAttribute?.('aria-expanded')!=='true';
                  // A Radix trigger with data-placeholder chose nothing; its
                  // hidden <select> sits on row 1 regardless (onlyfy "Mr").
                  if(role==='combobox' && node.hasAttribute?.('data-placeholder')) selectedValues.length=0;
                  const committed=tag==='select' || type==='radio' || type==='checkbox'
                    ||selectedValues.length>0 || Boolean(explicitValue)
                    ||closedTypeahead || closedSelectElement
                    ||((tag==='button' || (role==='button' && /^(true|listbox|menu|tree|dialog|grid)$/.test(node.getAttribute?.('aria-haspopup')||''))) && clean(node.innerText||node.textContent||''));

                  let nativeValid=true;
                  try { nativeValid=node.checkValidity(); } catch (_) {}
                  // A picker's SEARCH box is required and empty by design once a
                  // row is chosen (pcty input-select draws "Turkey" beside it).
                  // The browser's valueMissing is about the search text, not
                  // the answer the widget shows.
                  if(!nativeValid && node.validity?.valueMissing && selectedValues.length
                     && (kind==='combobox' || role==='combobox')) nativeValid=true;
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
                      `label[for="${(window.__eaaEsc||CSS.escape)(node.id)}"]`
                    )?.innerText : '',
                    node.closest?.('label')?.innerText,
                    // The one label of a one-control group (extract_fields says
                    // the same): Broadway's two dropdowns share id="search_input"
                    // and their labels point elsewhere, so the guard "relocated"
                    // the residency answer into the GDPR box (2026-11-06).
                    (n=>{for(let up=n.parentElement,d=0;up&&d<4;up=up.parentElement,d+=1){
                      if([...up.querySelectorAll('input:not([type="hidden"]),select,textarea')].some(x=>x!==n)) break;
                      const l=[...up.querySelectorAll('label')].find(x=>!x.contains(n));
                      if(l) return clean(l.innerText||'').slice(0,300);
                    }return '';})(node),
                    node.getAttribute?.('placeholder'),
                    node.getAttribute?.('name'),
                    node.getAttribute?.('data-automation-id'),
                    node.id,
                  ].filter(Boolean).join(' | '));

                  // An empty search box whose control holds chips answers
                  // with the chips (SmartRecruiters spl-multiselect: Bosch's
                  // committed rows read back "" and were rewritten).
                  if(!value && committed && selectedValues.length && role==='combobox') value=selectedValues.join('||');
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

    _CHIP_HOLDS_JS = r"""
    (node, wanted) => {
      // A chip input (mat-chip-input, a tag box) empties itself after every
      // pick; its answer is the chip it leaves beside it.
      const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
      const w = norm(wanted);
      // A Workday prompt's answer is its selectedItem chip, worded by the
      // tenant: "White" is held as "l. White (Canada)" (McKesson).
      if (node.getAttribute('data-uxi-widget-type') === 'selectinput') {
        const box = node.closest('[data-automation-id="multiSelectContainer"]') || node.parentElement?.parentElement;
        const rx = new RegExp('(^|[^\\p{L}])' + w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '([^\\p{L}]|$)', 'u');
        return !!box && [...box.querySelectorAll('[data-automation-id="selectedItem"]')]
          .some(chip => w && rx.test(norm(chip.innerText || chip.getAttribute('title'))));
      }
      const chipInput = node.matches('[class*="chip-input" i],[class*="tag-input" i],[class*="tagify" i]')
        || !!node.closest('[class*="chip-grid" i],[class*="chip-list" i],[class*="tags-input" i]');
      if (!chipInput) return false;
      let box = node.parentElement;
      for (let d = 0; box && d < 6; d++, box = box.parentElement) {
        const chips = box.querySelectorAll('[class*="chip" i]:not(input),[role="row"],[role="tab"],[class*="tag" i]:not(input)');
        for (const chip of chips) {
          const said = norm(chip.getAttribute('aria-label') || chip.innerText).replace(/\s*(cancel|close|remove|x|×)$/, '');
          if (said === w) return true;
        }
      }
      return false;
    }
    """

    def _chip_input_holds(self, field: DetectedField, expected: str) -> bool:
        """The chip a self-clearing chip input left for this answer.

        Sanofi's "Add Skill" cleared itself after each pick, every write
        read as refused and was repeated: six identical skill chips.
        """
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            return bool(target.count() and target.evaluate(self._CHIP_HOLDS_JS, str(expected or "")))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_chip_input_holds")
            return False

    def _live_field_matches(
        self,
        field: DetectedField,
        expected: str,
        *,
        settle: bool = True,
    ) -> bool:
        """Authoritative fast verification immediately after a fill operation."""
        if field.kind == "file":
            return self._file_evidence_present(field, expected)
        if field.kind in {"select", "combobox"} and (
            getattr(field, "multiple", False) or "||" in str(expected or "")
        ):
            # "A||B" is several answers whatever the markup says (Revolut's
            # button-input locations picker is not flagged multiple).
            return self._multi_select_matches(field, expected)
        if field.kind in {"select", "combobox", "text"} and self._chip_input_holds(field, expected):
            return True
        # A country button drawn as a flag alone has no value to read (Tally:
        # <img alt="TR flag">); the flag is the committed state.
        if field.kind in {"select", "combobox"} and hasattr(self, "_button_flag_shows_home"):
            try:
                flag_target = self.field_locator(field.key)
                if flag_target.count() and self._button_flag_shows_home(flag_target, expected):
                    return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_live_field_matches.flag")

        def state_matches(state: dict) -> bool:
            if not state:
                return False
            current = str(state.get("value") or "")
            selected_values = [
                str(item) for item in list(state.get("selectedValues") or [])
                if str(item).strip()
            ]
            if field.kind == "checkbox":
                wanted = checkbox_intent(expected)
                if wanted is None:
                    return False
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
                    # The carrier select may glue its code to the name the
                    # widget paints (Manatal: option "EUREuro", button "Euro").
                    return self._value_matches_expected(
                        field, selected_values[0], expected
                    ) or bool(current) and self._value_matches_expected(field, current, expected)
                evidence = selected_values or [current]
                return any(
                    self._value_matches_expected(field, item, expected)
                    for item in evidence
                )
            if field.kind == "tel":
                if not current.strip():
                    return False
                try:
                    target = self.field_locator(field.key)
                    allow_local = bool(
                        target.count()
                        and self._phone_country_verified_near_target(target)
                    )
                    # A box that masks to "(530) 123-4567" and has no country
                    # control beside it cannot hold "+90" at all (Ateko
                    # fxinnovation); the national number is the answer there.
                    if not allow_local and re.fullmatch(r"\(\d{3}\) \d{3}-\d{4}", str(current or "").strip()):
                        allow_local = not self._phone_has_separate_prefix_selector(target)
                    # Written in the shape the page's own example asks for.
                    if not allow_local and current and str(current).strip() == self._phone_in_stated_shape(target, expected):
                        return True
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
        # AN UNTICKED "No" IS NOT INVALID BECAUSE THE BROWSER SAYS SO. Hibob's
        # "Is current" is <input type=checkbox required> that the site itself
        # reports valid unticked; native valueMissing failed every "No" and
        # stopped the work-history row.
        if (
            field.kind == "checkbox" and checkbox_intent(expected) is False
            and not bool(state.get("ariaInvalid"))
        ):
            return True

        # Custom select/combobox widgets often keep aria-invalid=true until a
        # blur/close event even after the correct option is visibly selected.
        # Settle the UI once, then re-read the SAME live control before treating
        # that transient flag as a real validation failure.
        # OBSERVING IS NOT TOUCHING. The ordered loop asks this of every
        # answered field on every pass; the settle below pressed Tab on each
        # one still flagged aria-invalid, so the page jumped back to it and
        # down again between every two answers (Greenhouse: the screening
        # block, once per field). Only the writer settles its own control.
        if not settle:
            if bool(state.get("valid", True)):
                return True
            return bool(state.get("nativeValid", True))
        if not bool(state.get("valid", True)) and field.kind in {"select", "combobox"}:
            try:
                target = self.field_locator(field.key)
                if target.count():
                    try:
                        if str(target.get_attribute("aria-expanded") or "").casefold() == "true":
                            self._safe_escape()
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
            # box then held the applicant's address, React's own state held it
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
