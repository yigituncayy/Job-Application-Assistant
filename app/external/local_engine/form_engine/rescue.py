"""Second passes for controls the ordered fill could not reach.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant
from ..probe.vendor_frames import app_frames

from .... import obs
from ..action_words import sign_in_alternation
from ..models import DetectedField
from ..utils import normalize_text
from ..utils import stable_hash
from typing import Any
import re
from .common import (
    Scope,
)
from .constants import FormEngineConstants


class FieldRescueMixin(FormEngineConstants):
    """Second passes for controls the ordered fill could not reach."""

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
            "first_name": ("first name", "given name", "forename", "vorname", "voornaam"),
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
        phone_cc = re.sub(r"\D+", "", str(personal.get("phone_country_code") or applicant.dial()))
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
                ({beforeTop, beforeKey, profile, signin, numericNotPhoneSrc}) => {
                  profile = profile || {};
                  const cursorNode = beforeKey
                    ? document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(beforeKey)}"]`)
                    : null;
                  // Prefer the live element; fall back to the supplied number
                  // translated into the current frame when the node is gone.
                  const cursorAbsTop = cursorNode
                    ? cursorNode.getBoundingClientRect().top + window.scrollY
                    : (Number.isFinite(beforeTop) ? beforeTop + window.scrollY : Infinity);
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  // Same rule as extract_fields.js hiddenTypingBox: Workable's
                  // aria-hidden autofill boxes (name=city/country) sit in a
                  // 1x1 clipped wrapper; writing them appended to Address.
                  const hiddenTypingBox=el=>{
                    if(el.getAttribute?.('aria-hidden')==='true' && el.getAttribute?.('tabindex')==='-1') return true;
                    for(let cur=el.parentElement,d=0;cur&&d<6;cur=cur.parentElement,d++){
                      const b=cur.getBoundingClientRect();
                      if((b.width<=2||b.height<=2) && /(hidden|clip)/.test(getComputedStyle(cur).overflow)) return true;
                    }
                    return false;
                  };
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>2 && r.height>2 && s.display!=='none' && s.visibility!=='hidden'
                      && !hiddenTypingBox(el);
                  };
                  document.querySelectorAll('[data-eaa-core-contact]').forEach(
                    el=>el.removeAttribute('data-eaa-core-contact')
                  );
                  const applicationRoot=document.querySelector('[data-eaa-application-root="1"]')||document;
                  const excludedRegion=el=>{
                    if(el.closest?.('footer,[role="contentinfo"]')) return true;
                    if(window.__EAA?.friendForm?.(el)) return true;
                    // Job-page widgets (ABB/Phenom "Email this job to", "Create
                    // job alert", save-job, chatbot) are not the application.
                    if(/save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|refer[-_ ]?a[-_ ]?friend|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert/i
                        .test([el.id,el.name,el.getAttribute?.('aria-label'),el.getAttribute?.('placeholder')].join(' '))) return true;
                    for(let near=el.parentElement, d=0; near && d<4; d+=1, near=near.parentElement){
                      if(/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?|create job alert|get notified)\b/i
                          .test(String(near.innerText||'').slice(0,300))) return true;
                    }
                    const owner=el.closest?.('form,[role="form"],[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                    if(!owner || owner===applicationRoot) return false;
                    const text=norm(owner.innerText||owner.textContent||'');
                    const strong=/resume|curriculum vitae|cover letter|work experience|education|application question/.test(text)
                      || !!owner.querySelector('input[type="file"]');
                    // Sign-in buttons in any language (action_words.SIGN_IN_WORDS):
                    // Teamtailor's employee box has "Iniciar sesión" and took the e-mail.
                    const signInRx=signin ? new RegExp('^(?:'+signin+')$','i') : null;
                    const signsIn=Boolean(signInRx) && [...owner.querySelectorAll('button,input[type="submit"],[role="button"]')]
                      .some(b=>signInRx.test(norm(b.innerText||b.value||b.getAttribute('aria-label')||'')));
                    return (/newsletter|subscribe|job alert|marketing|promotional|sign in|log in|member login/.test(text) || signsIn) && !strong;
                  };
                  // A PICKER'S SEARCH BOX IS NOT A TEXT FIELD. Selectize/select2/
                  // choices empty their typing box once a row is chosen; typed
                  // into here, "Istanbul" wiped Kinguin's chosen City row.
                  const pickerSearchBox=el=>!!el.closest?.('.selectize-control,.select2-container,.choices,[class*="select2-"]')
                    || el.getAttribute?.('role')==='combobox'
                    || /^(list|both)$/.test(el.getAttribute?.('aria-autocomplete')||'');
                  const controls=[...applicationRoot.querySelectorAll(
                    'input:not([type="hidden"]):not([type="file"]):not([type="password"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]),textarea'
                  )].filter(el=>visible(el)&&!excludedRegion(el)&&!pickerSearchBox(el));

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
                          // A LABEL OVER AN ICONED INPUT-GROUP starts left of the box: HEM's narrow
                          // "E-Mail:" overlapped its envelope-prefixed box by 11 px, the wider
                          // "Vorname :" two rows up by 31, and the first name was written into
                          // the e-mail after every field. Left-aligned just above counts too.
                          const leftAligned=o.q.left<=r.left+4 && r.left-o.q.left<=80;
                          return row || (above>=-3 && above<=110 && (overlapX>Math.min(30,r.width*.2) || leftAligned));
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
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    const labelled=clean(el.getAttribute('aria-labelledby'));
                    if(labelled){
                      const text=clean(labelled.split(/\s+/).map(id=>{
                        const n=document.getElementById(id);
                        return n?.innerText||n?.textContent||'';
                      }).join(' '));
                      // ONE "Zip code / City" LABEL OVER TWO BOXES: each box takes its
                      // own part (Schwarz SAP UI5: the city box got the postcode).
                      const parts=text.split(/\s*\/\s*/).filter(Boolean);
                      const sharing=[...document.querySelectorAll('input,textarea')]
                        .filter(n=>n.getAttribute('aria-labelledby')===el.getAttribute('aria-labelledby'));
                      if(parts.length>1 && sharing.length===parts.length) return parts[sharing.indexOf(el)];
                      // UI5 re-render left only the SECOND box holding the label:
                      // its grid cell follows the first box's cell.
                      if(parts.length===2){
                        const cell=el.closest?.('[id*="Grid-wrapperfor-"]');
                        const prev=cell&&cell.previousElementSibling;
                        if(prev && !prev.querySelector('label') && prev.querySelector('input.sapMInputBaseInner')) return parts[1];
                      }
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
                    // THE FIELD'S OWN BLOCK, HOWEVER DEEP THE WIDGET. Levi9's
                    // phone box sits four wrappers under <h6 class="input-field
                    // __label">Phone number*</h6>; the geometric guess took
                    // "Email address*" from the next column and the e-mail was
                    // written into the phone box on every pass (2026-11-17).
                    for(let up=el.parentElement, d=0; up && d<6; up=up.parentElement, d+=1){
                      // The dial picker beside the number is part of this field.
                      if([...up.querySelectorAll('input:not([type="hidden"]),textarea,select')].filter(visible).length>1) break;
                      const lab=[...up.querySelectorAll('label,legend,h1,h2,h3,h4,h5,h6,[class*="label" i]')]
                        .find(n=>!n.contains(el) && clean(n.innerText||n.textContent||''));
                      if(lab) return clean(lab.innerText||lab.textContent||'');
                    }
                    // ITS OWN NAME BEATS THE NEAREST TEXT. A date's "Day" box sat under
                    // "Email *" and was filled with the e-mail (2026-12-26).
                    const said=clean(el.getAttribute('aria-label'));
                    if(said && !/^(?:text|input|field|text ?(?:field|input|box|area)|required)$/i.test(said)) return said;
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
                  const seen=new Set();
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
                    // [PROFILE-FIRST] first_name: Zoe" back to back, four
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
                    // type=tel only asks for a keypad (Hibob's Desired salary).
                    const numericNotPhone=new RegExp(numericNotPhoneSrc);
                    const classify=(type,ac,hint)=>{
                    let semantic='';
                    if(type==='email' || ac==='email' || /\b(e-?mail|email address|emailadresse|adres e-?mail)\b/.test(hint)) semantic='email';
                    else if(numericNotPhone.test(hint) && !/(phone|telephone|mobile|telefon|gsm)/.test(ownLabel)) semantic='';
                    // The extension box is not the number (Sanofi's "Phone Extension").
                    else if(/(extension|durchwahl|dahili)/.test(ownLabel+' '+hint) || /\bext\b/.test(ownLabel)) semantic='';
                    else if(type==='tel' || ac.startsWith('tel') || (!explicitNonPhone && /\b(phone|phone number|telephone|mobile|telefon|numer telefonu|gsm)\b/.test(hint))) semantic='phone';
                    // ONE BOX FOR BOTH IS THE FULL NAME. Ashby's "First and Last
                    // name." matched "last name" here and this rescue wrote
                    // "Sample" over the full name after every field.
                    else if(/\b(full ?name|first (and|&|\/) last name|first name (and|&|\/) (last name|surname)|name (and|&|\/) surname|vor(?:name)?-? ?(?:und|&) ?nachname|nome e cognome|nombre y apellidos?|volledige naam|voornaam (?:\+|en|&) ?achternaam|vollst(?:a|ä)ndiger name|nom complet|nombre completo|nome completo|ad soyad)\b/.test(hint)) semantic='full_name';
                    else if(ac==='given-name' || /\b(first name|given name|forenames?|firstname|givenname|imie|imię|vorname|voornaam|prenom)\b/.test(hint)) semantic='first_name';
                    else if(ac==='family-name' || /\b(last name|surname|family name|lastname|familyname|nazwisko|nachname|achternaam|cognome|apellido)\b/.test(hint)) semantic='last_name';
                    else if(ac==='name' || /\b(full name|fullname|applicant name|candidate name|imie i nazwisko|imię i nazwisko)\b/.test(hint)) semantic='full_name';
                    else if(ac==='address-level2' || /\b(city|town|miasto|stadt|ville|citta|ciudad)\b/.test(hint)) semantic='city';
                    else if(/^(name|naam|nom|nombre|nome)$|\byour name\b/.test(hint)) semantic='generic_name';
                    return semantic;
                    };
                    let semantic=classify(type,ac,hint);
                    // THE CONTROL'S OWN LABEL BEATS ITS NAME. BlueIT's "Naam"
                    // box is name="form_fields[email]"; read together, the
                    // e-mail went into the surname. When the label says what it
                    // is, it decides; a label naming something the attributes
                    // did not is never overruled by them.
                    if(semantic && ownLabel && type!=='email' && type!=='tel' && !ac){
                      const byLabel=classify('','',ownLabel);
                      if(byLabel!==semantic && (byLabel || /\b(naam|name|nom|nombre|nome|isim)\b/.test(ownLabel))) semantic=byLabel||'generic_name';
                    }
                    if(semantic) seen.add(semantic);
                    if((semantic==='phone' || semantic==='city') && historyOwner(el)) continue;
                    // The employer's phone is not the applicant's (Paylocity
                    // workHistory.companyPhone got the profile number).
                    if(semantic && /\b(spouse|partner|husband|wife|next of kin|guardian|company|employer|organi[sz]ation|firm|school|university|institution|college|reference|referee|supervisor|manager|emergency|recruiter|arbeitgeber|firma|unternehmen|werkgever|bedrijf|empresa|entreprise|sirket|isveren|referr|recommend|doporu|empfohlen|consigliat|recomend|aanbevolen|polecon|tavsiye)/.test(hint)) continue;
                    // "Enter the employee BNY email address or N/A": N/A was overwritten
                    // with the applicant's own address three times (2026-12-26).
                    if(semantic && /\b(employee|colleague)\b.{0,30}\b(e-?mail|phone|name)\b|\bor n ?\/? ?a\b|\be-? ?mail newsletter\b|\bnewsletter or blog\b/.test(ownLabel)) continue;
                    if((el.getAttribute && el.getAttribute('data-eaa-deliberate-blank')) || el.closest?.('[data-eaa-other-card]')) continue;
                    // A REFEREE'S ROW: its Email sits beside "Reference Name 2" and
                    // names nobody itself (Flexjet got the applicant's e-mail x3).
                    if(semantic && (n=>{for(let a=n.parentElement,d=0;a&&d<6;d+=1,a=a.parentElement){const k=a.querySelectorAll('input:not([type=hidden]),select,textarea').length;if(k>8)break;if(k>=2&&/(^|[^a-z])(referen|referee|years?\s+known)/i.test(String(a.innerText||'').slice(0,400)))return true;}return false;})(el)) continue;
                    if(semantic==='phone' && stepperOwner(el)) continue;
                    // THE DIAL PICKER IS NOT THE NUMBER BOX. Oracle labels its
                    // country-code combobox "Phone Number" and shows "+90";
                    // read as a phone holding only a prefix, it had the whole
                    // number typed into it on every pass and the correct code
                    // was destroyed. A control that opens a list is a picker.
                    if(semantic==='phone' && (el.tagName==='SELECT'
                       || el.getAttribute('role')==='combobox'
                       || /^(listbox|true)$/.test(el.getAttribute('aria-haspopup')||'')
                       || /^(list|both)$/.test(el.getAttribute('aria-autocomplete')||''))) continue;

                    // A split phone widget may pre-populate only its dial code
                    // (e.g. Recruitee shows Ireland +353). That is NOT an
                    // applicant phone number and must be repaired rather than
                    // treated as a completed field.
                    const dialOnly = semantic==='phone' && /^\+\s*\d{1,4}$/.test(value);
                    // A NAME THE SITE PARSED IS NOT THE APPLICANT'S NAME.
                    // Michael Page read the uploaded CV and wrote "ännlich"
                    // into Nachname; a non-empty box was skipped here and the
                    // application went on under that surname. Identity is a
                    // record: a prefill that does not contain the profile's
                    // own value is replaced.
                    const own=norm(profile[semantic]||'');
                    // A name keeps its letters: norm() folds "Zoë" into the
                    // profile's "Zoe", and a parser's ğ (or "Zoe Sample"
                    // in First name) passed as correct. Case may differ.
                    const exactName=v=>clean(v).toLowerCase()===clean(profile[semantic]||'').toLowerCase();
                    const wrongPrefill = Boolean(value) && Boolean(own)
                      && (['first_name','last_name'].includes(semantic)
                        ? !exactName(value)
                        : semantic==='email' && !norm(value).includes(own));
                    if(value && !dialOnly && !wrongPrefill) continue;
                    raw.push({el,semantic,hint,value,dialOnly});
                  }
                  const hasLast=raw.some(x=>x.semantic==='last_name');
                  const out=[];
                  const used=new Set();
                  for(const item of raw){
                    let semantic=item.semantic;
                    // "Naam" beside "Voornaam" is the surname, beside a last
                    // name it is the first name; alone it is the whole name.
                    if(semantic==='generic_name') semantic=hasLast||seen.has('last_name') ? 'first_name'
                      : seen.has('first_name') ? 'last_name' : 'full_name';
                    if(!semantic || used.has(semantic)) continue;
                    item.el.setAttribute('data-eaa-core-contact', semantic);
                    used.add(semantic);
                    out.push({semantic,hint:item.hint.slice(0,180)});
                  }
                  return out;
                }
                """,
                {
                    "beforeTop": before_top, "beforeKey": before_key or "",
                    "profile": {"first_name": first, "last_name": last, "email": email},
                    "signin": sign_in_alternation(),
                    "numericNotPhoneSrc": self._NUMERIC_NOT_PHONE_RX.pattern,
                },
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
                    if not country_ok and not getattr(self, "_phone_country_ready", False):
                        country_ok = self._answer_dial_field_first()
                    # A DIAL CONTROL BESIDE THE BOX OWNS THE COUNTRY. Revolut's
                    # "+90" button sits next to the number; written before
                    # that button was set, the box got "+905301234566" and the
                    # site rejected it once the dial said +90 too.
                    dial_beside = False
                    try:
                        dial_beside = bool(loc.evaluate(
                            """el => { let c = el.parentElement;
                              for (let i = 0; c && i < 6; i++, c = c.parentElement) {
                                const d = [...c.querySelectorAll('[data-eaa-phone-trigger],select,[aria-haspopup="listbox"],button,input[type=button]')]
                                  .find(x => x !== el && /country code|dial|calling code|phone country|ländervorwahl|indicatif|prefijo/i
                                    .test((x.getAttribute('aria-label') || '') + ' ' + (x.getAttribute('name') || ''))
                                    || x.hasAttribute('data-eaa-phone-trigger'));
                                if (d) return true;
                              } return false; }"""
                        ))
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_rescue_core_contact_fields.dial_beside")
                    if not country_ok and phone and dial_beside:
                        fill_value = phone.lstrip('0')
                    elif not country_ok and phone:
                        fill_value = f"+{phone_cc}{phone.lstrip('0')}"
                        # A type="number" box drops the "+" and reads empty.
                        if str(loc.get_attribute("type") or "").casefold() == "number":
                            fill_value = fill_value.lstrip("+")
                    elif country_ok:
                        # The writer's own format choice: a box that keeps
                        # "+90" in its text (Recruitee) read a bare number as
                        # "+53 ..." and flipped the country to Cuba.
                        try:
                            candidates = self._phone_candidates_for_target(loc, value)
                            if candidates:
                                fill_value = candidates[0]
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "_rescue_core_contact_fields.phone_format")
                rpni = False
                if semantic == "phone":
                    try:
                        rpni = bool(loc.evaluate("n => n.classList.contains('PhoneInputInput')"))
                    except Exception:  # noqa: BLE001
                        rpni = False
                if rpni:
                    # react-phone-number-input: emptying the box resets its
                    # country to US ("+1 905..."); country first, digits after
                    # the "+90" it then shows (dLocal, 2026-11-17).
                    country = loc.locator(
                        "xpath=ancestor::*[contains(@class,'PhoneInput')][1]//select[contains(@class,'PhoneInputCountrySelect') or @name='phoneCountry' or contains(@class,'rrui__select__native')]"
                    ).first
                    if country.count():
                        country.select_option(applicant.phone_country().iso2, timeout=3_000)
                        self.page.wait_for_timeout(300)
                    loc.click(timeout=1200)
                    loc.press("End")
                    loc.press_sequentially(self._format_phone_for_widget(value, split_prefix=True), delay=30)
                else:
                    loc.fill(fill_value, timeout=1200)
                try:
                    loc.press("Tab", timeout=500)
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_rescue_core_contact_fields")
                self.page.wait_for_timeout(50)
                current = str(loc.input_value(timeout=500) or "").strip()
                current_digits = re.sub(r"\D+", "", current)
                accepted = bool(current)
                if semantic == "phone" and current.startswith("+") and applicant.dial() and not applicant.starts_with_dial(current_digits):
                    # HIS DIGITS UNDER ANOTHER COUNTRY ARE NOBODY'S NUMBER. ADP's
                    # Home Phone kept its Canada flag: "+1 530 123 4567" (IT
                    # Support Co-op, 2026-12-21). The widget takes the dial from
                    # a typed "+90"; if it still will not, the box is emptied.
                    local = re.sub(r"\D", "", str(value or ""))
                    local = applicant.strip_dial(local)
                    try:
                        loc.fill("", timeout=1200)
                        loc.press_sequentially(f"{applicant.dial_code()}{local}", delay=25)
                        loc.press("Tab", timeout=500)
                        self.page.wait_for_timeout(200)
                        current = str(loc.input_value(timeout=500) or "").strip()
                        current_digits = re.sub(r"\D+", "", current)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_rescue_core_contact_fields.foreign_dial")
                    if current.startswith("+") and applicant.dial() and not applicant.starts_with_dial(current_digits):
                        try:
                            loc.fill("", timeout=1200)
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "_rescue_core_contact_fields.foreign_clear")
                        print(f"      [CONTACT-RESCUE] phone: yabancı ülke kodu değişmedi ({current[:3]}); boş bırakıldı")
                        current_digits = ""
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
                ({beforeTop, beforeKey, signin}) => {
                  const cursorNode = beforeKey
                    ? document.querySelector(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(beforeKey)}"]`)
                    : null;
                  // Prefer the live element; fall back to the supplied number
                  // translated into the current frame when the node is gone.
                  const cursorAbsTop = cursorNode
                    ? cursorNode.getBoundingClientRect().top + window.scrollY
                    : (Number.isFinite(beforeTop) ? beforeTop + window.scrollY : Infinity);
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  // Same rule as extract_fields.js hiddenTypingBox: Workable's
                  // aria-hidden autofill boxes (name=city/country) sit in a
                  // 1x1 clipped wrapper; writing them appended to Address.
                  const hiddenTypingBox=el=>{
                    if(el.getAttribute?.('aria-hidden')==='true' && el.getAttribute?.('tabindex')==='-1') return true;
                    for(let cur=el.parentElement,d=0;cur&&d<6;cur=cur.parentElement,d++){
                      const b=cur.getBoundingClientRect();
                      if((b.width<=2||b.height<=2) && /(hidden|clip)/.test(getComputedStyle(cur).overflow)) return true;
                    }
                    return false;
                  };
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), s=getComputedStyle(el);
                    return r.width>2 && r.height>2 && s.display!=='none'
                      && s.visibility!=='hidden' && !el.disabled && !el.readOnly
                      && !hiddenTypingBox(el);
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
                    if(window.__EAA?.friendForm?.(el)) return true;
                    // Job-page widgets (ABB/Phenom "Email this job to", "Create
                    // job alert", save-job, chatbot) are not the application.
                    if(/save[-_ ]?job|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job|refer[-_ ]?a[-_ ]?friend|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert/i
                        .test([el.id,el.name,el.getAttribute?.('aria-label'),el.getAttribute?.('placeholder')].join(' '))) return true;
                    for(let near=el.parentElement, d=0; near && d<4; d+=1, near=near.parentElement){
                      if(/^\s*(?:email this job|share this job|send this job|refer a friend|save (?:this )?job|job alerts?|create job alert|get notified)\b/i
                          .test(String(near.innerText||'').slice(0,300))) return true;
                    }
                    const owner=el.closest?.('form,[role="form"],[class*="newsletter" i],[class*="subscribe" i],[class*="login" i]');
                    if(!owner || owner===applicationRoot) return false;
                    const text=norm(owner.innerText||owner.textContent||'');
                    const strong=/resume|curriculum vitae|cover letter|work experience|education|application question/.test(text)
                      || !!owner.querySelector('input[type="file"]');
                    // Sign-in buttons in any language (action_words.SIGN_IN_WORDS):
                    // Teamtailor's employee box has "Iniciar sesión" and took the e-mail.
                    const signInRx=signin ? new RegExp('^(?:'+signin+')$','i') : null;
                    const signsIn=Boolean(signInRx) && [...owner.querySelectorAll('button,input[type="submit"],[role="button"]')]
                      .some(b=>signInRx.test(norm(b.innerText||b.value||b.getAttribute('aria-label')||'')));
                    return (/newsletter|subscribe|job alert|marketing|promotional|sign in|log in|member login/.test(text) || signsIn) && !strong;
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
                          // A LABEL OVER AN ICONED INPUT-GROUP starts left of the box: HEM's narrow
                          // "E-Mail:" overlapped its envelope-prefixed box by 11 px, the wider
                          // "Vorname :" two rows up by 31, and the first name was written into
                          // the e-mail after every field. Left-aligned just above counts too.
                          const leftAligned=o.q.left<=r.left+4 && r.left-o.q.left<=80;
                          return row || (above>=-3 && above<=110 && (overlapX>Math.min(30,r.width*.2) || leftAligned));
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
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      const text=clean(lab?.innerText||lab?.textContent||'');
                      if(text) return text;
                    }
                    const labelled=clean(el.getAttribute('aria-labelledby'));
                    if(labelled){
                      const text=clean(labelled.split(/\s+/).map(id=>{
                        const n=document.getElementById(id);
                        return n?.innerText||n?.textContent||'';
                      }).join(' '));
                      // ONE "Zip code / City" LABEL OVER TWO BOXES: each box takes its
                      // own part (Schwarz SAP UI5: the city box got the postcode).
                      const parts=text.split(/\s*\/\s*/).filter(Boolean);
                      const sharing=[...document.querySelectorAll('input,textarea')]
                        .filter(n=>n.getAttribute('aria-labelledby')===el.getAttribute('aria-labelledby'));
                      if(parts.length>1 && sharing.length===parts.length) return parts[sharing.indexOf(el)];
                      // UI5 re-render left only the SECOND box holding the label:
                      // its grid cell follows the first box's cell.
                      if(parts.length===2){
                        const cell=el.closest?.('[id*="Grid-wrapperfor-"]');
                        const prev=cell&&cell.previousElementSibling;
                        if(prev && !prev.querySelector('label') && prev.querySelector('input.sapMInputBaseInner')) return parts[1];
                      }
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
                    // THE FIELD'S OWN BLOCK, HOWEVER DEEP THE WIDGET. Levi9's
                    // phone box sits four wrappers under <h6 class="input-field
                    // __label">Phone number*</h6>; the geometric guess took
                    // "Email address*" from the next column and the e-mail was
                    // written into the phone box on every pass (2026-11-17).
                    for(let up=el.parentElement, d=0; up && d<6; up=up.parentElement, d+=1){
                      // The dial picker beside the number is part of this field.
                      if([...up.querySelectorAll('input:not([type="hidden"]),textarea,select')].filter(visible).length>1) break;
                      const lab=[...up.querySelectorAll('label,legend,h1,h2,h3,h4,h5,h6,[class*="label" i]')]
                        .find(n=>!n.contains(el) && clean(n.innerText||n.textContent||''));
                      if(lab) return clean(lab.innerText||lab.textContent||'');
                    }
                    // ITS OWN NAME BEATS THE NEAREST TEXT. A date's "Day" box sat under
                    // "Email *" and was filled with the e-mail (2026-12-26).
                    const said=clean(el.getAttribute('aria-label'));
                    if(said && !/^(?:text|input|field|text ?(?:field|input|box|area)|required)$/i.test(said)) return said;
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
                  // A PICKER'S SEARCH BOX IS NOT A TEXT FIELD. Selectize/select2/
                  // choices empty their typing box once a row is chosen; typed
                  // into here, "Istanbul" wiped Kinguin's chosen City row.
                  const pickerSearchBox=el=>!!el.closest?.('.selectize-control,.select2-container,.choices,[class*="select2-"]')
                    || el.getAttribute?.('role')==='combobox'
                    || /^(list|both)$/.test(el.getAttribute?.('aria-autocomplete')||'');
                  const controls=[...applicationRoot.querySelectorAll(
                    'input:not([type="hidden"]):not([type="file"]):not([type="password"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]),textarea'
                  )].filter(el=>visible(el)&&!excludedRegion(el)&&!pickerSearchBox(el));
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
                    // [PROFILE-FIRST] first_name: Zoe" back to back, four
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
                    // THE BOX'S OWN NAME BEATS ITS NEIGHBOUR'S. cezanneHR's
                    // <input id="location" placeholder="Location"> sits under
                    // "LinkedIn profile"; the nearby text made it the LinkedIn
                    // box and the URL went into Location -- "No results found",
                    // three applications looped (2026-11-05/06).
                    const ownHint=norm([el.name, el.id, ac, el.getAttribute('aria-label'), placeholder].filter(Boolean).join(' '));
                    const ownOther=!/\blinkedin\b/.test(ownHint)
                      && /\b(location|city|town|address|street|postal|zip|country|state|province|region|phone|mobile|tel|email|e mail|first name|last name|surname|salary|notice)\b/.test(ownHint);
                    if(/\blinkedin\b/.test(hint) && !ownOther
                       && /(url|profile|profil|link|linkedin)/.test(hint)) semantic='linkedin_url';
                    else if(ac==='postal-code'
                       || /\b(postal code|postcode|post code|zip code|zip|plz|postleitzahl|kod pocztowy)\b/.test(hint)) semantic='postal_code';
                    else if(ac==='street-address'
                       || ((/^address\b|\baddress\s*\*?$|\b(street address|address line 1|street and number|adres|adresse|indirizzo)\b/).test(hint)
                           && !/email address|e mail address|web address|website address/.test(hint)
                           // Address Line 2/3 hold no profile fact (Oracle).
                           && !/\baddress[\s-]*(?:line)?[\s-]*[23]\b/.test(hint))) semantic='street_address';
                    else if(ac==='address-level1'
                       || /\b(state|province|region)\b/.test(hint)) semantic='state';
                    else if(ac==='address-level2'
                       || /\b(city|town|miasto|stadt|ville|citta|ciudad)\b/.test(hint)) semantic='city';
                    else if(/\b(personal website|website url|portfolio url|portfolio|homepage|website)\b/.test(hint)
                       && !/\blinkedin\b/.test(hint)) semantic='website';
                    if(historyOwner(el) && ['street_address','postal_code','state','city'].includes(semantic)) continue;
                    // "Company Website" is the employer's site, not the applicant's GitHub.
                    if(semantic && /\b(spouse|partner|husband|wife|next of kin|guardian|company|employer|organi[sz]ation|firm|school|university|institution|college|reference|referee|supervisor|manager|emergency|recruiter|arbeitgeber|firma|unternehmen|werkgever|bedrijf|empresa|entreprise|sirket|isveren|referr|recommend|doporu|empfohlen|consigliat|recomend|aanbevolen|polecon|tavsiye)/.test(hint)) continue;
                    // "Enter the employee BNY email address or N/A": N/A was overwritten
                    // with the applicant's own address three times (2026-12-26).
                    if(semantic && /\b(employee|colleague)\b.{0,30}\b(e-?mail|phone|name)\b|\bor n ?\/? ?a\b|\be-? ?mail newsletter\b|\bnewsletter or blog\b/.test(ownLabel)) continue;
                    if((el.getAttribute && el.getAttribute('data-eaa-deliberate-blank')) || el.closest?.('[data-eaa-other-card]')) continue;
                    // A REFEREE'S ROW: its Email sits beside "Reference Name 2" and
                    // names nobody itself (Flexjet got the applicant's e-mail x3).
                    if(semantic && (n=>{for(let a=n.parentElement,d=0;a&&d<6;d+=1,a=a.parentElement){const k=a.querySelectorAll('input:not([type=hidden]),select,textarea').length;if(k>8)break;if(k>=2&&/(^|[^a-z])(referen|referee|years?\s+known)/i.test(String(a.innerText||'').slice(0,400)))return true;}return false;})(el)) continue;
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
                {"beforeTop": before_top, "beforeKey": before_key or "", "signin": sign_in_alternation()},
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
        phone_cc = re.sub(r"\D+", "", str(personal.get("phone_country_code") or applicant.dial()))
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
        scopes.extend(frame for frame in app_frames(self.page) if frame is not self.page.main_frame)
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
                elif re.search(r"\b(extension|ext|durchwahl|dahili)\b", normalize_text(str(info.get("own") or ""))):
                    semantic = ""
                elif input_type == "tel" or autocomplete.startswith("tel") or re.search(r"\b(phone|telephone|mobile|telefon|gsm)\b", hint):
                    semantic = "phone"
                elif re.search(
                    r"\b(first (and|&|/) last name|first name (and|&|/) (last name|surname)"
                    r"|name (and|&|/) surname|vor(?:name)?-? ?(?:und|&) ?nachname|nome e cognome|nombre y apellidos?)\b",
                    hint,
                ):
                    semantic = "full_name"
                elif autocomplete == "given-name" or re.search(r"\b(first name|given name|firstname|vorname|prenom)\b", hint):
                    semantic = "first_name"
                elif autocomplete == "family-name" or re.search(r"\b(last name|surname|family name|lastname|nachname|cognome)\b", hint):
                    semantic = "last_name"
                elif autocomplete == "name" or re.search(r"\b(full name|applicant name|candidate name|your full name)\b", hint):
                    semantic = "full_name"
                if semantic == "phone" and info.get("picker"):
                    continue  # the dial-code picker, not the number box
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
                (vocab) => {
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
                  // Only the application's own boxes. Teamtailor's employee
                  // login ("\u00bfYa trabajas en Orbital?" + "Iniciar sesi\u00f3n") sits
                  // outside the application form; this page-wide scan read it
                  // as a question and the model wrote a sentence into it.
                  const applicationRoot=document.querySelector('[data-eaa-application-root="1"]');
                  const signInRx=vocab && vocab.signin ? new RegExp('^(?:'+vocab.signin+')$','i') : null;
                  const plain=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'');
                  const loginBox=el=>{
                    const owner=el.closest?.('form,[role="form"]');
                    if(!owner || !signInRx) return false;
                    if(applicationRoot && (owner===applicationRoot || owner.contains(applicationRoot))) return false;
                    return [...owner.querySelectorAll('button,input[type="submit"],[role="button"]')]
                      .some(b=>signInRx.test(plain(b.innerText||b.value||b.getAttribute('aria-label')||'')));
                  };
                  const controls=[...document.querySelectorAll(
                    'textarea,[contenteditable="true"],[role="textbox"]'
                  )].filter(el=>{
                    if(!visible(el)) return false;
                    if(el.tagName==='INPUT') return false;
                    if(el.disabled || el.readOnly || el.getAttribute('aria-disabled')==='true') return false;
                    if(applicationRoot && !applicationRoot.contains(el)) return false;
                    if(loginBox(el)) return false;
                    return true;
                  });

                  const ownValue=el=>{
                    if(el.tagName==='TEXTAREA') return clean(el.value);
                    return clean(el.innerText || el.textContent || '');
                  };
                  const explicitLabel=el=>{
                    const parts=[];
                    if(el.id){
                      const lab=document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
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
                    // A BOX WITH ITS OWN SENTENCE IS NOT THE QUESTION ABOVE IT.
                    // Workday (Jabil): "If you are currently a contingent worker,
                    // enter your Jabil Contingent Worker ID" is not question-shaped,
                    // so the walk took "Gross salary expectations?" above it and a
                    // salary sentence went into the worker-ID box.
                    if(explicit.split(' ').length>=4) return explicit;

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
                """,
                {"signin": sign_in_alternation()},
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

            # AN OPTIONAL "IF YES..." BOX FOLLOWS ITS QUESTION. Scripps' "If
            # yes, in what capacity?" sat under "employed by Scripps? No"; the
            # filler skipped it and this rescue wrote two sentences into it.
            if not bool(row.get("required", True)) and re.match(
                r"(?i)\s*(?:if\s+(?:yes|so|no|applicable|other|selected)|wenn\s+ja|falls\s+ja|si\s+oui|en caso afirmativo|indien ja)\b",
                prompt,
            ):
                self._free_text_rescue_completed.add(rescue_id)
                continue

            # A HISTORY HE DOES NOT HAVE STAYS EMPTY HERE TOO. The site redrew
            # the box and dropped the "left blank" stamp, so "Describe any
            # Volunteer Experience" was written again (Oracle, 2026-12-25).
            from .answer_selection import _NO_SUCH_HISTORY
            if not bool(row.get("required", True)) and _NO_SUCH_HISTORY.search(prompt) \
                    and not prompt.strip().endswith("?"):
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
            # PAY IS POLICY, NOT PROSE. "What are your salary requirements?" was
            # answered "competitive and aligned with market rates": no figure
            # (UltiPro, 2026-12-25). The country's own amount comes first.
            answer = ""
            try:
                plan = self._agent_policy_plan(field) or {}
                if str(plan.get("intent") or "").startswith(("SALARY", "REFERRAL_SOURCE", "LANGUAGE_FLUENCY")) and str(plan.get("action") or "").startswith("fill"):
                    answer = str(plan.get("value") or "")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "free_text_rescue.pay")
            print(f"      [FREE-TEXT-RESCUE] {'POLICY' if answer else 'AI'} -> {prompt[:160]}")
            try:
                answer = answer or self.ai_field_resolver(field)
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
                      // ADP marks every question aria-invalid from load, its error
                      // label empty: a stale flag over our own text is not a fault
                      // (JHFOSTER stalled with the answer written, 2026-12-21).
                      invalid:el.getAttribute('aria-invalid')==='true' && (()=>{
                        const ids=String(el.getAttribute('aria-describedby')||'').split(/\s+/).filter(Boolean);
                        const near=[...ids.map(i=>document.getElementById(i)).filter(Boolean),
                          ...(el.parentElement?el.parentElement.querySelectorAll('[role=alert],[class*="error" i]'):[])];
                        return near.some(n=>String(n.innerText||n.textContent||'').trim().length>0);
                      })(),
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
        # WHAT THIS PASS MUST NOT OPEN.
        #
        # On a site that builds the work history and education from the CV, a
        # collapsed "+ Add" under Education is not a section to reveal: it is
        # an empty card. A live SmartRecruiters run clicked it, the blank
        # Institution box became a required unanswered field, and an
        # application that was complete stopped for a human.
        # An add button creates a card in every language, whoever wrote the
        # history: the old English-only, site-history-only guard let the
        # Portuguese "Adicionar" through (action_words.ADD_ENTRY_WORDS).
        from ..action_words import add_entry_alternation

        never = (
            r"(submit|apply|save|send|delete|remove|sign\s*out|log\s*out|cancel"
            r"|withdraw|collapse|back|previous|gonder|kaydet|sil|iptal|geri"
            # The advert is not a section of the form. HR-ON's "+ Show job
            # posting" poured the job text into every field's context and
            # the applicant's Mobile read as an employer phone (Dalux).
            r"|(?:job|position|vacancy|role)\s*(?:posting|description|details|advert|ad)\b"
            r"|stillingsopslag|stellenanzeige|stellenbeschreibung|offre d.emploi|ilan\w*"
            r"|(?<![\w])(?:" + add_entry_alternation() + r")(?![\w]))"
        )
        try:
            result = self._scope.evaluate(
                r"""
                (arg) => {
                  const NEVER = new RegExp(arg.never, 'i');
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
                  const widgetFurniture = el => {
                    // A BUTTON INSIDE A PICKER IS THE PICKER'S. Oracle draws "x"
                    // (Remove value for the Country field.) and a caret (Open the
                    // drop-down list for Country.) beside its combobox input; they
                    // were read as a two-option radio and as collapsed section
                    // headers, clicked, and the committed "Turkiye" was emptied.
                    // The nearest wrapper holding any input holds only that one
                    // picker input.
                    let node = el.parentElement;
                    for (let depth = 0; node && depth < 3; depth++, node = node.parentElement) {
                      const inputs = [...new Set(node.querySelectorAll(
                        'input:not([type="hidden"]),select,textarea,[role="combobox"]'))];
                      if (!inputs.length) continue;
                      return inputs.length === 1 && inputs[0].matches(
                        'select,[role="combobox"],[aria-autocomplete],[aria-haspopup="listbox"]');
                    }
                    return false;
                  };
                  const clickable = [...document.querySelectorAll(
                    'button,a[href],[role="button"],summary,[aria-expanded]')]
                    .filter(el => vis(el) && !inChrome(el));

                  // 1. an explicit expand-all control -- only while a section
                  // header still reports itself shut. SuccessFactors keeps
                  // "Expand all sections" on screen with every section open;
                  // it was clicked four times per pass and the page jumped.
                  const headers = clickable.filter(el =>
                    el.matches('button,[role="button"],summary,a') && el.hasAttribute('aria-expanded'));
                  const anyShut = !headers.length
                    || headers.some(el => el.getAttribute('aria-expanded') === 'false');
                  for (const el of (anyShut && !arg.expandAllDone ? clickable : [])) {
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
                    // One press per header: a header that stays "false" after it
                    // was opened (SuccessFactors) was pressed on every step.
                    if (el.getAttribute('data-eaa-expand-tried')) continue;
                    // A header whose panel is already on screen is open, whatever
                    // its flag says: SuccessFactors keeps aria-expanded="false" on
                    // open sections, and pressing it CLOSED them (Miniclip: the
                    // Work Experience "Add" vanished, 30 steps of toggling).
                    {
                      const ctl = (el.getAttribute('aria-controls') || '').split(/\s+/).filter(Boolean)
                        .map(id => document.getElementById(id)).filter(Boolean);
                      if (ctl.some(panel => vis(panel) && panel.innerText.trim().length > 0)) continue;
                    }
                    const t = label(el).replace(/\s+/g, ' ');
                    if (!t || t.length > 80 || NEVER.test(t)) continue;
                    // A header opens a panel; it does not itself hold inputs,
                    // and it is not one: SuccessFactors' "How do you identify?"
                    // is <input aria-expanded> and was toggled every pass.
                    if (el.matches('input,textarea,select') || el.disabled) continue;
                    if (el.querySelector('input,textarea,select')) continue;
                    // A combobox/listbox toggle also uses aria-expanded and must
                    // not be opened here -- the field pipeline owns those.
                    const role = (el.getAttribute('role') || '').toLowerCase();
                    if (role === 'combobox' || role === 'listbox' || role === 'option') continue;
                    if (el.closest('[role="combobox"],[role="listbox"]')) continue;
                    if (widgetFurniture(el)) continue;
                    // A popup trigger opens a floating picker, not a panel:
                    // PeopleForce's "+90" dial button (aria-haspopup="dialog")
                    // was clicked here and left its country list open over
                    // the form.
                    const popup = (el.getAttribute('aria-haspopup') || '').toLowerCase();
                    if (popup && popup !== 'false') continue;
                    el.setAttribute('data-eaa-expand-tried', '1');
                    el.click(); clicked++; texts.push(t.slice(0, 40));
                  }
                  return {clicked, strategy: 'headers', text: texts.join(' | ')};
                }
                """,
                {"never": never, "expandAllDone": getattr(self, "_expand_all_url", None) == self.page.url},
            ) or {}
            result = dict(result)
            if result.get("strategy") == "expand_all" and int(result.get("clicked") or 0):
                # Once per page: a control that stays on screen after opening
                # everything is not evidence that anything is still shut.
                self._expand_all_url = self.page.url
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

    def fill_cover_letter_textareas(self) -> int:
        """Fill only an explicit cover-letter LONG-TEXT control.

        V62 and older matched the whole surrounding container and even allowed
        ordinary ``text`` inputs. On BambooHR a large section contained both
        Address and Cover Letter, so the cover letter was written into Address.
        The contract is now fail-closed: textarea/rich-text only, and the field's
        own label must explicitly describe a cover/motivation letter.
        """
        text = self.answer_engine.profile.cover_letter_text(
            company=self.job.company, title=self.job.title, description=self.job.description, location=getattr(self.job, "location", "")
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
            if self._is_cover_letter_question(field):
                continue
            if self._semantic_profile_kind(field) == "street_address":
                continue
            self.fill_field(field, text)
            changed += 1
        return changed
