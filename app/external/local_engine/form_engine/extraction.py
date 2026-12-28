"""Reading the live DOM into an ordered queue of DetectedField.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from ..utils import german_profile_name_kind

from .... import obs
from ..models import DetectedField
from ..utils import looks_like_country_option_list
from ..utils import normalize_text
from ..utils import stable_hash
from dataclasses import replace
from playwright.sync_api import Locator
from typing import Any
import copy
import re
from .common import (
    _browser_script,
    _birth_date_part,
    _date_part_of_options,
)
from ..probe import deep_script, eval_deep
from .constants import FormEngineConstants

from .uploads import FileUploadMixin


#: HOW A SECTION EXPLAINS ITS ASTERISK, IN THE LOCALES THIS ENGINE MEETS.
#:
#: "Fields marked with * are required." is a sentence ABOUT the star. It is not
#: a star on the field it happens to sit above, and reading it as one made
#: every control in the section required. Two things identify the sentence and
#: neither can appear in one control's own label: it names the marking
#: ("marked with", "gekennzeichnet"), or it speaks of FIELDS in the plural.
_LEGEND_MARKS = re.compile(
    r"\b(marked|indicat\w+|denote\w*|gekennzeichnet|marqu\w+|contrassegnat\w+|"
    r"marcad\w+|isaretli|i\u015faretli|i\u015faretlenmi\u015f|gemarkeerd|aangeduid|oznaczon\w+)\b",
    re.I,
)
_LEGEND_PLURAL = re.compile(
    r"\b(fields|felder|pflichtfelder|champs|campos|campi|velden|alanlar|pola)\b",
    re.I,
)


#: A label ending in its required marker, or the field's own error naming it
#: mandatory. "(not required)" / "optional" never match.
_REQUIRED_MARK_RX = re.compile(
    r"(?:[(\[]\s*(?:required|pflichtfeld|erforderlich|obligatoire|obbligatorio|obligatorio|"
    r"verplicht|zorunlu)\s*[)\]]\s*$)"
    r"|(?:\b(?:ist ein pflichtfeld|is a required field|is required|est obligatoire|"
    r"es obligatorio|is verplicht)\b)",
    re.I | re.M,
)


#: What a site says when a box is EMPTY, in the locales this engine meets. It
#: is never the question: a field labelled "This field is required." asks
#: nothing, and a model handed that as the prompt has no way to answer it.
_VALIDATION_TEXT = re.compile(
    r"^[\W\d_]*(?:this\s+)?(?:field|answer|question|value)?\s*"
    r"(?:is\s+required|required|cannot|can't|must\b|please\s+(?:provide|enter|select|choose|fill)|"
    r"zorunlu|gerekli|l(?:ü|u)tfen|pflichtfeld|erforderlich|bitte\s|obligatoire|veuillez|"
    r"obbligatorio|obligatorio|verplicht)",
    re.I,
)


def _rows_really_read(kind: str, rows: Any, value: str) -> list[str]:
    """The list's rows, or [] when only the shown value has been loaded.

    ADP's picker fetches its rows on open: closed, Country read as a list of
    one ("United States"), so the job was dropped as US-only although Turkey
    was in it (2026-12-27).
    """
    found = [str(item) for item in (rows or []) if str(item).strip()]
    if kind == "combobox" and len(found) == 1 and found[0].strip() == str(value or "").strip():
        return []
    return found


def _shadow_multi(loc: Locator) -> bool:
    """A shadow control whose host is a multi-select web component."""
    try:
        return bool(loc.evaluate(
            "el => { for (let n = el, i = 0; n && i < 12; i++) {"
            " if (/^spl-multiselect/i.test(String(n.tagName || ''))) return true;"
            " n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null; }"
            " return false; }"
        ))
    except Exception:  # noqa: BLE001
        return False


def _looks_like_validation_text(text: str) -> bool:
    """Is this the page complaining, rather than the page asking?"""
    return bool(_VALIDATION_TEXT.match(str(text or "").strip()))


def _strip_required_legend(text: str) -> str:
    """Drop the section's own explanation of the asterisk from ``text``.

    Only the explanation goes. "Title *" and "Title is required." are this
    field's own words and both survive, because a single control never
    describes itself in the plural and never says what a mark means.
    """
    kept: list[str] = []
    for part in re.split(r"([.;|])", str(text or "")):
        if "*" in part and (_LEGEND_MARKS.search(part) or _LEGEND_PLURAL.search(part)):
            continue
        kept.append(part)
    return "".join(kept)


class FieldExtractionMixin(FormEngineConstants):
    """Reading the live DOM into an ordered queue of DetectedField."""

    #: Ids/labels of a job page's own widgets (save to cart, e-mail this job,
    #: job alert, chatbot): never part of an application.
    _JOB_PAGE_WIDGET_RX = re.compile(
        r"save[-_ ]?job|saved job|to job cart|job[-_ ]?cart|email[-_ ]?(?:this[-_ ]?)?job|share[-_ ]?(?:this[-_ ]?)?job"
        r"|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|job[-_ ]?alert|chatbot|talent[-_ ]?community"
        # Arm's shadow-DOM "AI-Powered Search" (textarea#search-query) made the
        # job page read as an open form; Apply was never looked for (2026-11-15).
        r"|^search[-_ ]?query$|ai[-_ ]?powered search",
        re.I,
    )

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
            cleaned = FieldExtractionMixin._clean_label(candidate)
            if not cleaned or bad.search(cleaned):
                continue
            # A toggle's own captions sit in the same context blob as the
            # question. They are the ANSWER vocabulary and can never be the
            # question -- a control labelled "No" is a control with no label.
            if normalize_text(cleaned) in FormEngineConstants._ANSWER_CAPTION_WORDS:
                continue
            return cleaned
        return ""

    @classmethod
    def _looks_like_placeholder(cls, value: str) -> bool:
        """Yer tutucu / 'Select One' metni cevap sayılmamalı."""
        text = " ".join(str(value or "").split())
        if not text:
            return False
        return bool(cls._PLACEHOLDER_RX.match(text))

    @staticmethod
    def _is_explicit_blank_field(field: DetectedField) -> bool:
        # A trap is named by its OWN label. Oracle's e-mail step carries a
        # hidden "honeypot" box beside Email; read through context_text, the
        # word marked Email and "I agree with the terms" blank-by-design and
        # the required consent blocked Next.
        text = normalize_text(str(field.label or ""))
        return any(phrase in text for phrase in (
            "please leave this field blank",
            "leave this field blank",
            "do not fill this field",
            "do not complete this field",
            "if you are human leave this blank",
            "honeypot",
        ))

    @staticmethod
    def _shadow_control_info(locator: Locator) -> dict[str, Any]:
        """Return bounded semantic context for a locator inside open Shadow DOM."""
        try:
            # Wrapped in the deep-DOM prelude so `__EAA.labelText` is
            # guaranteed to exist: this runs on pages the probes may not have
            # touched yet.
            return dict(locator.evaluate(deep_script(
                r"""
                el => {
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                  const root=el.getRootNode?.() || document;
                  const own=[el.getAttribute('type'),el.getAttribute('autocomplete'),
                    el.getAttribute('name'),el.id,el.getAttribute('placeholder'),
                    el.getAttribute('aria-label'),el.getAttribute('title'),
                    el.getAttribute('data-testid'),el.getAttribute('data-qa')];
                  const labels=[];
                  const drawn=clean(el.getAttribute('data-eaa-shadow-select')||'');
                  if(drawn) labels.push(drawn);
                  if(!drawn && el.id && root.querySelector){
                    try{
                      const lab=root.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(el.id)}"]`);
                      if(lab && clean(lab.innerText||lab.textContent||'')) labels.push(lab.innerText||lab.textContent||'');
                    }catch(_){}
                  }
                  const owner=el.closest?.('label');
                  if(owner) labels.push(owner.innerText||owner.textContent||'');
                  // A UI5 CONTROL'S NAME IS ON ITS HOST. Nearest text called
                  // Ryanair's "When are you available to start?" by the section
                  // heading "Application Information" and Country of Residence
                  // "Skip to main content" (2026-12-12). The file uploader has
                  // its own rule below.
                  if(root.host && /^UI5-/.test(root.host.tagName) && !/file-uploader/i.test(root.host.tagName)){
                    const host=root.host;
                    let said=clean(host.getAttribute('accessible-name')||'');
                    if(!said){
                      const item=host.closest('[ui5-form-item]');
                      const lab=item && item.querySelector('[slot="labelContent"]');
                      if(lab && item.querySelectorAll('[ui5-input],[ui5-select],[ui5-combobox],[ui5-date-picker],[ui5-textarea]').length===1) said=clean(lab.textContent);
                    }
                    // A PICKER WRAPS A SECOND UI5 CONTROL: the box in the inner
                    // one read "Open Picker" (its calendar icon) while the
                    // question sat on the outer host, and Belden's required
                    // start date was sent empty (SuccessFactors, 2026-12-27).
                    for(let up=host; !said || /^open picker$/i.test(said);){
                      up=up.getRootNode?.().host;
                      if(!up || !/^UI5-/.test(up.tagName)){ if(/^open picker$/i.test(said)) said=''; break; }
                      said=clean(up.getAttribute('accessible-name')||up.getAttribute('title')||'');
                    }
                    // "... to start work. Required": the marker, not a complaint.
                    said=said.replace(/([.?!:])\s*Required$/,'$1 *');
                    if(said.length>=2) labels.unshift(said);
                  }
                  // A DRAWN SELECT'S OWN TEXT IS ITS VALUE, NOT ITS NAME. Red
                  // Bull's cosmos-select dial box shows "+90" in a span of its
                  // own shadow root; picked as the nearest text it became the
                  // label, and the refreshed value equal to it read as empty.
                  // With nothing else inside, the label is looked for beside
                  // the host ("Telefonnummer").
                  const ownShown=clean(el.innerText||el.textContent||'');
                  // A UI5 FILE UPLOADER IS NAMED BY THE BLOCK AROUND ITS HOST.
                  // SuccessFactors' new apply page (Hiab): the geometric search
                  // below picked the page's "Skip to main content" link and the
                  // CV slot "Resume / CV" was never fed (2026-11-17).
                  if(String(el.getAttribute('type')||'').toLowerCase()==='file' && root.host
                     && /file-uploader/i.test(root.host.tagName+' '+(root.host.getAttribute('data-testid')||''))){
                    // The uploader's own furniture ("Browse", "Uploaded On: 17
                    // Nov 2026 · File Size: 91.5 KB") is not a name.
                    const bare=t=>clean(String(t||'').replace(/Browse/gi,' ')
                      .replace(/Uploaded On:[^·\n]*·?/gi,' ')
                      .replace(/File Size:\s*[\d.,]+\s*[KMG]?B/gi,' '));
                    for(let up=root.host.parentElement, prev=root.host, d=0; up && d<12; prev=up, up=up.parentElement, d+=1){
                      if(up.querySelectorAll('[data-testid="file-uploader"],[ui5-file-uploader]').length>1){
                        // Two slots in one block (Cover Letter + Others): this
                        // slot's words are the siblings just above its branch.
                        const parts=[];
                        for(let sib=prev.previousElementSibling; sib && parts.length<3; sib=sib.previousElementSibling){
                          if(sib.querySelector('[data-testid="file-uploader"],[ui5-file-uploader]')) break;
                          const t=bare(sib.innerText||''); if(t) parts.unshift(t);
                        }
                        const said=clean(parts.join(' ')).slice(0,220);
                        if(said.length>=3) labels.push(said);
                        break;
                      }
                      const said=bare(up.innerText||'').slice(0,220);
                      if(said.length>=3){ labels.push(said); break; }
                    }
                  }
                  // A SIBLING <label> WITHOUT "for" IS THE CONTROL'S OWN. Raise
                  // (LWC): <input class="checkbox-overlap"><label>Terms</label>,
                  // the input drawn over its label; the geometric search below
                  // skipped the covered label and took the one ABOVE, so the
                  // SMS box was ticked as "Terms" and Apply stayed disabled
                  // (2026-12-21). A tick box's words follow it; a box's precede.
                  if(!labels.length){
                    const tick=/^(checkbox|radio)$/i.test(String(el.getAttribute('type')||''));
                    const sib=tick ? el.nextElementSibling : el.previousElementSibling;
                    if(sib && sib.tagName==='LABEL' && (!sib.htmlFor || sib.htmlFor===el.id)){
                      const said=clean(sib.innerText||sib.textContent||'');
                      if(said.length>=2) labels.push(said);
                    }
                  }
                  for(const scope of [root, root.host ? root.host.getRootNode?.() : null]){
                  if(labels.length || !scope || !scope.querySelectorAll) continue;
                  if(true){
                    try{
                      const r=el.getBoundingClientRect();
                      const nearby=[...scope.querySelectorAll(
                        'label,legend,[class*="label" i],p,span'
                      )].slice(0,240).map(node=>{
                        const q=node.getBoundingClientRect();
                        const text=clean(node.innerText||node.textContent||'');
                        const above=r.top-q.bottom;
                        const overlapX=Math.min(r.right,q.right)-Math.max(r.left,q.left);
                        const centerY=Math.abs((r.top+r.bottom-q.top-q.bottom)/2);
                        const leftGap=r.left-q.right;
                        const sameRow=centerY<=26 && leftGap>=-12 && leftGap<=360;
                        const valid=text && text.length<=150 && text!==ownShown
                          && !node.contains(el) && !(el.contains?.(node)) && !(root.host && node.contains(root.host))
                          && (sameRow || (above>=-4 && above<=100 && overlapX>20));
                        return {text,valid,score:sameRow ? centerY*3+Math.abs(leftGap)
                          : 500+Math.abs(above)};
                      }).filter(item=>item.valid).sort((a,b)=>a.score-b.score);
                      if(nearby[0]) labels.push(nearby[0].text);
                    }catch(_){}
                  }
                  }
                  // A LIGHTNING CHECKBOX'S WORDS LIVE OUTSIDE ITS SHADOW ROOT.
                  // Adecco's consents are <lightning-input> boxes with an empty
                  // label; the sentence sits beside the component in the light
                  // DOM. Named "checkbox checkbox-11", the marketing opt-in was
                  // ticked as if it were the required privacy consent. The
                  // nearest composed ancestor that holds this one box and some
                  // text is its label.
                  if(!labels.some(t=>clean(t)) && /checkbox|radio/i.test(String(el.getAttribute('type')||el.getAttribute('role')||''))){
                    let node=el;
                    for(let depth=0;node && depth<10;depth++){
                      const r2=node.getRootNode?.();
                      node=node.parentElement || ((r2 && r2.nodeType===11) ? r2.host : null);
                      if(!node) break;
                      const text=clean(window.__EAA.deepTextOf(node,600));
                      if(text.length>500) break;
                      if(text.length>=10){ labels.push(text); break; }
                    }
                  }
                  let context='';
                  // A LONE BOX CALLED "YES" IS NAMED BY ITS QUESTION (the
                  // light-DOM rule of extract_fields.js, for a shadow tree):
                  // Cpl's "I agree to Cpl's Privacy Policy ... *" was an
                  // optional box "Yes" and Submit was refused (2026-12-12).
                  if(/checkbox/i.test(String(el.getAttribute('type')||el.getAttribute('role')||''))
                     && /^(yes|true|evet|ja|oui|s[ií]|sim|tak|ano|da|kyllä|igen)\s*\*?$/i.test(clean(labels.find(t=>clean(t))||''))){
                    const said=clean(labels.find(t=>clean(t))||'');
                    let node=el;
                    for(let depth=0;node && depth<6;depth++){
                      const r2=node.getRootNode?.();
                      node=node.parentElement || ((r2 && r2.nodeType===11) ? r2.host : null);
                      if(!node) break;
                      if((window.__EAA.deepQueryWithin(node,'input:not([type=hidden]),select,textarea,[role=checkbox],[role=radio],[role=combobox]')||[]).some(x=>x!==el)) break;
                      const asked=[...node.querySelectorAll('label,legend,[class*="label" i],[class*="question" i]')]
                        .filter(x=>!x.contains(el)).map(x=>clean(x.innerText||x.textContent||''))
                        .find(t=>t.length>=8 && t.length<=900 && t!==said);
                      if(asked){ labels.unshift(asked); context=asked; break; }
                    }
                  }
                  let cur=el.parentElement;
                  for(let depth=0;cur && depth<4;depth++,cur=cur.parentElement){
                    const text=clean(cur.innerText||cur.textContent||'');
                    // Keep only the nearest bounded field wrapper. Combining
                    // every ancestor can leak an Email label into Full Name.
                    if(!context && text && text.length<320) context=text;
                  }
                  // THE SECTION THIS CONTROL LIVES IN.
                  //
                  // The walk above uses parentElement, which STOPS at a shadow
                  // boundary. Inside a web-component ATS it therefore never
                  // leaves <spl-input>, and every field's context came back as
                  // its own label repeated: Title's was
                  // "text off spl-form-element_15 Title* Title* Title is required."
                  //
                  // With no section text, nothing could tell that Title sat in
                  // an employment card beside Company / Office location / From
                  // / To. It fell through to the honorific rule and the
                  // applicant's salutation was typed into the job-title box --
                  // where the site's autocomplete turned "Mr" into "Señor".
                  //
                  // Climb the COMPOSED tree instead: parentElement, and when
                  // that runs out, the shadow host. Stop at the first ancestor
                  // that says more than this one field does.
                  let section='';
                  let sectionNode=null;
                  {
                    let node=el;
                    for(let depth=0;node && depth<14;depth++){
                      const root=node.getRootNode?.();
                      const parent=node.parentElement
                        || ((root && root.nodeType===11) ? root.host : null);
                      if(!parent) break;
                      node=parent;
                      // Composed-tree text: a light-DOM ancestor's innerText
                      // omits everything its web-component children render, so
                      // the Experience card read as "Fields marked with * are
                      // required. I currently work here Cancel Save" -- with
                      // Title, Company and Office location all missing.
                      const text=clean(window.__EAA.deepTextOf(node,900));
                      // The LARGEST ancestor that still fits, not the first.
                      // Taking the first one over a length floor gave Title a
                      // "section" of "Title * Title is required." -- its own
                      // error message, which is not a section and told the
                      // classifier nothing about the card it sits in.
                      if(text.length>700) break;
                      if(text.length>=40){ section=text; sectionNode=node; }
                    }
                  }
                  // HOW MANY QUESTIONS THAT SECTION HOLDS.
                  //
                  // A star inside a section speaks for the section's ONE
                  // control ("Resume *" over a single file input) and for no
                  // one when the section is a card of six ("Title *" cannot
                  // make Company, Office location and Description required).
                  // This is the same scoping the light-DOM extractor applies;
                  // it is counted here, in the pass that already walked to the
                  // node, so it costs no extra round trip.
                  let sectionControls=0;
                  if(sectionNode){
                    try{
                      sectionControls=window.__EAA.deepQueryWithin(
                        sectionNode,
                        'input:not([type=hidden]):not([type=button]):not([type=submit]),'
                        +'textarea,select,[role=combobox],[role=checkbox]'
                      ).length;
                    }catch(_){}
                  }
                  // THE QUESTION AS THE APPLICANT READS IT.
                  //
                  // A <label for> can hold nothing but the required marker and
                  // the site's own error text: SmartRecruiters' Nationality box
                  // resolved to "*" and then to "* This field is required.",
                  // and the field reached the model as an unlabeled required
                  // control that nothing could answer. The smallest composed
                  // ancestor that says a whole short thing is the question.
                  let nearText='';
                  {
                    let node=el;
                    for(let depth=0;node && depth<10;depth++){
                      const root=node.getRootNode?.();
                      node=node.parentElement
                        || ((root && root.nodeType===11) ? root.host : null);
                      if(!node) break;
                      const text=clean(window.__EAA.deepTextOf(node,1000));
                      if(text.length<3 || !/[^\W\d_]/u.test(text)) continue;
                      // A LONG QUESTION IS STILL THE QUESTION while its block
                      // holds this one control: a 361-character salary question
                      // was read as "text question_<uuid>" and sent empty.
                      if(text.length>200){
                        let controls=9;
                        try{ controls=window.__EAA.deepQueryWithin(node,
                          'input:not([type=hidden]),textarea,select,[role=combobox]').length; }catch(_){}
                        if(text.length>900 || controls!==1) break;
                      }
                      nearText=text.replace(/\s*\b\d+\s*\/\s*\d+$/,'');
                      break;
                    }
                  }
                  // THE HEADING ABOVE IS PART OF THE QUESTION. A form built of
                  // one item per control (UI5 on SuccessFactors) has no section
                  // under 700 characters, so "Title" under "Work Experience
                  // (Please enter your current/most recent employer)" read the
                  // same as the Mr/Mrs Title beside First Name, and the job
                  // title was answered "Mr". The nearest earlier sibling that
                  // holds text and no control is that heading.
                  let lead='';
                  {
                    const ctrlSel='input:not([type=hidden]):not([type=button]):not([type=submit]),'
                      +'textarea,select,[role=combobox],[role=checkbox],[role=radio]';
                    const ownLabel=clean(window.__EAA?.labelText?.(el)||'').toLowerCase();
                    let node=el;
                    for(let depth=0;node && depth<10 && !lead;depth++){
                      let sib=node.previousElementSibling;
                      for(let k=0;sib && k<8 && !lead;k++,sib=sib.previousElementSibling){
                        const text=clean(window.__EAA.deepTextOf(sib,260));
                        if(text.length<3 || text.length>200 || text.toLowerCase()===ownLabel) continue;
                        let controls=1;
                        try{ controls=window.__EAA.deepQueryWithin(sib,ctrlSel).length; }catch(_){}
                        if(!controls) lead=text;
                        else break;
                      }
                      const root=node.getRootNode?.();
                      node=node.parentElement
                        || ((root && root.nodeType===11) ? root.host : null);
                    }
                  }
                  const ownText=clean(own.filter(Boolean).join(' '));
                  // The applicant-facing name, resolved the same way every
                  // other probe resolves it: aria-label, then <label for=> in
                  // the control's OWN root, then the host component's `label`
                  // attribute. Never attribute soup -- a phone box came back
                  // labelled "tel off spl-form-element_5 Phone number", which
                  // matches nothing and is what the model was asked about.
                  const declared=clean(window.__EAA?.labelText?.(el) || '');
                  const labelText=clean(labels.filter(Boolean).join(' ')) || declared;
                  return {
                    type:clean(el.getAttribute('type')).toLowerCase(),
                    autocomplete:clean(el.getAttribute('autocomplete')).toLowerCase(),
                    // A multiselect's search box is empty; its answer is the
                    // chips (Bosch: every chosen row read back as "").
                    value:(()=>{
                      let host=null;
                      for(let n=el,i=0;n&&i<12;i++){
                        if(/^spl-multiselect/i.test(String(n.tagName||''))){host=n;break;}
                        n=n.parentElement||(n.getRootNode&&n.getRootNode().host)||null;
                      }
                      if(host){
                        const chips=[];
                        const walk=(r,d)=>{ if(!r||d>6) return; for(const c of r.querySelectorAll('*')){
                          if(/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(c.className||''))){const t=clean(c.textContent); if(t) chips.push(t);}
                          if(c.shadowRoot) walk(c.shadowRoot,d+1);} };
                        walk(host.shadowRoot,0);
                        if(chips.length) return chips.join('||');
                      }
                      return clean('value' in el ? el.value : el.innerText);
                    })(),
                    checked:Boolean(el.checked || el.getAttribute('aria-checked')==='true'),
                    // A control that opens a list is a picker, whatever its
                    // label says (the dial-code box is labelled "Phone Number").
                    picker:el.tagName==='SELECT' || el.getAttribute('role')==='combobox'
                      || /^(listbox|true)$/.test(el.getAttribute('aria-haspopup')||'')
                      || /^(list|both)$/.test(el.getAttribute('aria-autocomplete')||''),
                    own:ownText.slice(0,500),
                    declared:declared.slice(0,300),
                    label:labelText.slice(0,500),
                    nearText:nearText.slice(0,500),
                    context:context.slice(0,500),
                    section:section.slice(0,700),
                    sectionControls,
                    lead:lead.slice(0,200),
                    hint:clean([ownText,labelText,context,section,lead].filter(Boolean).join(' ')).slice(0,1400)
                  };
                }
                """
            )) or {})
        except Exception:
            return {}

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
        # ONE TRIP FOR THE WHOLE INVENTORY. This used to ask, per cached
        # field, count + is_visible + evaluate + bounding_box: four round
        # trips each, on every extraction. A SmartRecruiters form with ~30
        # shadow controls spent 2,216 trips and 35 s here in one fill -- the
        # "cache" cost more than reading the page. Same checks, one script.
        keys = [str(field.key or "") for field in cached]
        try:
            states = eval_deep(
                self._scope,
                r"""
                (keys) => {
                  const NS=window.__EAA;
                  const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                  return keys.map(key => {
                    const nodes=NS.deepQueryAll(`[data-eaa-field="${(window.__eaaEsc||CSS.escape)(key)}"]`);
                    // A key the page now carries twice names no single control.
                    if(nodes.length!==1) return null;
                    const el=nodes[0];
                    const r=el.getBoundingClientRect();
                    if(!(r.width>0 && r.height>0) || getComputedStyle(el).visibility==='hidden') return null;
                    const type=String(el.getAttribute?.('type')||'').toLowerCase();
                    const role=String(el.getAttribute?.('role')||'').toLowerCase();
                    let value=clean(el.value||el.getAttribute?.('aria-valuetext')||el.getAttribute?.('data-value')||'');
                    // A multiselect's answer is its chips, here too: this
                    // refresh read the empty search box, every answered
                    // question was "restored", and a rewrite added
                    // "Accounting" (SmartRecruiters Kanz, 2026-12-20).
                    for(let n=el,i=0;n&&i<12;i++){
                      if(/^spl-multiselect/i.test(String(n.tagName||''))){
                        const chips=[];
                        const walk=(r,d)=>{ if(!r||d>6) return; for(const c of r.querySelectorAll('*')){
                          if(/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(c.className||''))){const t=clean(c.textContent); if(t&&!chips.includes(t)) chips.push(t);}
                          if(c.shadowRoot) walk(c.shadowRoot,d+1);} };
                        walk(n.shadowRoot,0);
                        if(chips.length) value=chips.join('||');
                        break;
                      }
                      n=n.parentElement||(n.getRootNode&&n.getRootNode().host)||null;
                    }
                    // A contenteditable has no .value (AFAS ProseMirror "Motivatie":
                    // the refreshed cache said '' over a written letter).
                    const editable=String(el.getAttribute?.('contenteditable')||'').toLowerCase();
                    if(!value && (editable==='true'||role==='textbox')) value=clean(el.innerText||el.textContent||'');
                    if(type==='checkbox'||role==='checkbox') value=(el.checked||el.getAttribute?.('aria-checked')==='true')?'Yes':'No';
                    if(type==='file' && el.files?.length) value=[...el.files].map(f=>f.name).join(', ');
                    let valid=true; try{valid=typeof el.checkValidity==='function'?el.checkValidity():el.getAttribute?.('aria-invalid')!=='true';}catch(_){}
                    const shown=(role==='combobox'||el.tagName==='BUTTON')?clean(el.innerText||el.textContent||''):'';
                    return {value,shown,valid,error:valid?'':clean(el.validationMessage||''),top:r.top};
                  });
                }
                """,
                keys,
                default=None,
            )
        except Exception:  # noqa: BLE001
            states = None
        if not isinstance(states, list) or len(states) != len(cached) or any(s is None for s in states):
            return None
        refreshed: list[DetectedField] = []
        for field, state in zip(cached, states):
            value = str(state.get("value") or "")
            # A DRAWN COMBOBOX HAS NO .value. Red Bull's cosmos-select shows
            # its chosen "+90" as text only; the refresh read '' and the
            # answered dial code held Submit as unanswered. The text it
            # painted when first read (the site default, kept as the label)
            # and a placeholder ("– –", "Bitte wählen") are not answers.
            shown = str(state.get("shown") or "")
            if (
                not value and shown and field.kind == "combobox"
                and re.search(r"\w", shown)
                and normalize_text(shown) != normalize_text(field.label)
                and not self._PLACEHOLDER_RX.search(shown)
                and not self._DROPDOWN_PLACEHOLDER_RX.search(shown)
            ):
                value = shown
            refreshed.append(replace(
                field,
                value=value,
                valid=bool(state.get("valid", True)),
                error=str(state.get("error") or ""),
                top=float(state.get("top", field.top) or field.top or 0.0),
            ))
        self._shadow_field_cache = refreshed
        self._shadow_field_cache_hits = int(
            getattr(self, "_shadow_field_cache_hits", 0)
        ) + 1
        if self._shadow_field_cache_hits == 1:
            print(f"      [FIELD-MAP] shadow inventory reused fields={len(refreshed)}")
        return list(refreshed)

    #: A CHOICE DRAWN WITHOUT AN <input>.
    #:
    #: SmartRecruiters' screening page asks its Yes/No questions with
    #: <spl-radio role="radio" value="1">. There is no input inside them, the
    #: value is "1"/"0" while the option READS "Yes"/"No", and the question
    #: itself is composed text on an ancestor. The shared extractor looked for
    #: inputs and found nothing, so "Will you now or in the future require an
    #: employment VISA?", "Are you fluent in English?" and "Are you fluent in
    #: the local language (German)?" were not merely unanswered -- they were
    #: never seen, and Submit was pressed against three empty required
    #: questions.
    _SHADOW_RADIO_GROUPS = r"""
        () => {
          const NS = window.__EAA;
          const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
          const seen = visible => {
            const r = visible.getBoundingClientRect();
            return r.width > 1 && r.height > 1
              && getComputedStyle(visible).visibility !== 'hidden';
          };
          for (const stale of NS.deepQueryAll('[data-eaa-radio-group^="sr"]')) {
            stale.removeAttribute('data-eaa-radio-group');
          }
          // THE LIGHT-DOM EXTRACTOR OWNS WHAT IT ALREADY TAGGED. Umantis puts
          // role="radio" on native inputs; this pass re-grouped them and
          // wrote sr0..sr4 over the e1..e5 container keys, so Bewerberpool
          // "vanished from the DOM" mid-write and every extraction missed the
          // shadow cache (extract_fields.js wipes light-DOM tags). Measured
          // live on Diehl.
          // ...and a NATIVE radio inside a shadow root is one too (Cpl's
          // Salesforce LWC perFORM: <input type=radio> in a shadow tree read
          // as two text boxes "Yes"/"No", already answered, and the required
          // question was never asked).
          const inShadow = el => { const r = el.getRootNode?.(); return !!(r && r.nodeType === 11 && r.host); };
          const radios = NS.deepQueryAll('[role=radio],input[type=radio]').filter(
            el => seen(el) && !el.hasAttribute('data-eaa-radio-group')
              && (el.getAttribute('role') === 'radio' || inShadow(el))
          );
          // The group is the nearest ancestor that holds more than this one
          // option: the question and its answers, and nothing else.
          const groups = new Map();
          for (const el of radios) {
            let node = el, group = null;
            for (let depth = 0; depth < 8 && node; depth++) {
              const root = node.getRootNode?.();
              node = node.parentElement
                || ((root && root.nodeType === 11) ? root.host : null);
              if (!node) break;
              if (NS.deepQueryWithin(node, '[role=radio],input[type=radio]').length > 1) {
                group = node;
                break;
              }
            }
            if (!group) continue;
            const owner = group.getAttribute('data-eaa-field') || '';
            if (owner && !owner.startsWith('s')) continue;
            if (!groups.has(group)) groups.set(group, []);
            groups.get(group).push(el);
          }
          const out = [];
          let index = 0;
          for (const [group, members] of groups) {
            const key = 'sr' + (index++);
            const options = [];
            let chosen = '';
            for (const member of members) {
              member.setAttribute('data-eaa-radio-group', key);
              const text = clean(NS.deepTextOf(member, 80))
                || clean(member.closest?.('label') ? NS.deepTextOf(member.closest('label'), 80) : '')
                || clean(member.getAttribute('aria-label'))
                || clean(member.value);
              options.push(text);
              const on = member.getAttribute('aria-checked') === 'true'
                || member.checked === true;
              if (on && !chosen) chosen = text;
            }
            group.setAttribute('data-eaa-field', key);
            // The question is what the group says once its own answers are
            // taken off the end of it.
            let label = clean(NS.deepTextOf(group, 900));
            for (const option of [...options].reverse()) {
              if (option && label.endsWith(option)) {
                label = label.slice(0, -option.length).trim();
              }
            }
            // THE GROUP CAN NAME ITS QUESTION INSTEAD OF SAYING IT. UI5 on
            // SuccessFactors: <div role=radiogroup aria-required="true"
            // aria-label="Are you allowed to work in Luxembourg?"> around
            // ui5-radio-buttons; the visible text was only the options, the
            // label came out empty and all three questions were dropped.
            const named = group.matches?.('[role=radiogroup]') ? group
              : (NS.closestDeep(group, '[role=radiogroup]') || group);
            if (!label) {
              const ids = clean(named.getAttribute('aria-labelledby')).split(' ').filter(Boolean);
              const byIds = ids.map(id => {
                const root = named.getRootNode?.();
                const hit = (root && root.getElementById ? root.getElementById(id) : null)
                  || document.getElementById(id);
                return hit ? clean(NS.deepTextOf(hit, 300)) : '';
              }).filter(Boolean).join(' ');
              label = clean(named.getAttribute('aria-label')) || byIds;
            }
            // The options' own box says nothing else: the question sits above it.
            for (let up = group, d = 0; !label && d < 3; d++) {
              const root = up.getRootNode?.();
              up = up.parentElement || ((root && root.nodeType === 11) ? root.host : null);
              if (!up) break;
              let said = clean(NS.deepTextOf(up, 900));
              for (const option of [...options].reverse()) {
                if (option && said.endsWith(option)) said = said.slice(0, -option.length).trim();
              }
              said = said.replace(/This field is required\.?/ig, '').trim();
              if (said) label = said;
            }
            const required = /\*\s*$/.test(label) || named.getAttribute('aria-required') === 'true';
            label = label.replace(/[*\s]+$/, '').trim();
            const box = group.getBoundingClientRect();
            out.push({
              key, label, options, value: chosen, required,
              top: box.top + (window.scrollY || 0),
            });
          }
          return out;
        }
    """

    def _extract_shadow_radio_groups(self) -> list[DetectedField]:
        """One field per shadow-DOM choice question, options and all."""
        try:
            rows = eval_deep(self._scope, self._SHADOW_RADIO_GROUPS, default=[]) or []
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_extract_shadow_radio_groups")
            return []
        fields: list[DetectedField] = []
        for row in rows:
            label = self._clean_label(str(row.get("label") or "")[:500])
            options = [str(item) for item in (row.get("options") or []) if str(item).strip()]
            if not label or len(options) < 2:
                continue
            key = str(row.get("key") or "")
            fields.append(DetectedField(
                key=key,
                fingerprint=stable_hash(
                    str(getattr(self._scope, "url", self.page.url) or ""),
                    normalize_text(label),
                    "|".join(normalize_text(item) for item in options),
                    "shadow-radio-group",
                ),
                kind="radio",  # type: ignore[arg-type]
                label=label,
                options=options,
                required=bool(row.get("required")),
                value=str(row.get("value") or ""),
                valid=True,
                error="",
                context_text=label[:1400],
                top=float(row.get("top") or 0.0),
                frame_url=str(getattr(self._scope, "url", self.page.url) or ""),
            ))
        if fields:
            print(f"      [SHADOW-OBSERVE] choice questions={len(fields)}")
        return fields

    def _adopt_shadow_pickers(self) -> None:
        """Give a web component's drawn select the combobox role it lacks.

        ADP's <sdf-select-simple aria-label="Select your currency type"> is
        div[role=button][aria-expanded] beside one closed role=listbox in the
        same shadow root. Nothing read it as a control: the salary went out
        without its currency, Next refused it and every ADP job of 2026-12-20
        ended as LOOP. One button, one list, one host that names them.
        """
        try:
            eval_deep(self._scope, r"""
              () => {
                const NS=window.__EAA, clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                const labelsOf=host=>{
                  const outer=host.getRootNode();
                  const by=host.id && outer.querySelector ? outer.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(host.id)}"]`) : null;
                  // "hidelabel": the form group around the host draws the name.
                  // Softchoice (ADP) Country and Province were read as nothing,
                  // so a Turkish postcode met Canada (2026-12-22).
                  let drawn=null;
                  for(let up=host.parentElement,d=0; up && d<4 && !drawn; up=up.parentElement,d++){
                    if([...up.querySelectorAll('input:not([type=hidden]),textarea,select,'+host.localName)].filter(n=>n!==host && !host.contains(n)).length) break;
                    const own=[...up.querySelectorAll('label')].filter(l=>clean(l.textContent));
                    if(own.length===1) drawn=own[0];
                  }
                  return {by,drawn};
                };
                const needed=(host,{by,drawn})=>[by,drawn].some(l=>l && /\*\s*$/.test(clean(l.textContent)))
                  || host.required===true || /^(|true|required)$/.test(host.getAttribute('required') ?? 'no');
                // ADP's "State*" is plain "State" once Country is Turkey: what a
                // list needs is read again on every pass (2026-12-27).
                for(const btn of NS.deepQueryAll('[data-eaa-shadow-select]')){
                  const host=btn.getRootNode().host;
                  if(!host) continue;
                  if(needed(host,labelsOf(host))) btn.setAttribute('aria-required','true');
                  else {
                    btn.removeAttribute('aria-required');
                    btn.setAttribute('data-eaa-shadow-select', String(btn.getAttribute('data-eaa-shadow-select')).replace(/\s*\*\s*$/,''));
                  }
                }
                for(const btn of NS.deepQueryAll('[role="button"][aria-expanded]:not([aria-haspopup]),button[aria-expanded]:not([aria-haspopup]):not([role])')){
                  const root=btn.getRootNode(), host=root.host;
                  if(!host) continue;
                  const lists=root.querySelectorAll('[role="listbox"]');
                  // The rows may be slotted from the light page (<sdf-select-item
                  // role=option> under the host).
                  if(lists.length!==1 || !(lists[0].querySelector('[role="option"]') || host.querySelector('[role="option"]'))) continue;
                  if(root.querySelectorAll('[role="button"][aria-expanded],button[aria-expanded]').length!==1) continue;
                  // Its own filter box (filterable="true": JHFOSTER's "Where did
                  // you hear about this opening?") belongs to the list.
                  const foreign=[...root.querySelectorAll('select,textarea,input:not([type=hidden])')]
                    .filter(i=>!(i.getAttribute('role')==='combobox' && lists[0].id && i.getAttribute('aria-controls')===lists[0].id));
                  if(foreign.length) continue;
                  const {by,drawn}=labelsOf(host);
                  const name=clean(host.getAttribute('label') || (typeof host.label==='string' ? host.label : '')
                    || (by && by.textContent) || host.getAttribute('aria-label') || (drawn && drawn.textContent));
                  if(!name) continue;
                  for(const i of root.querySelectorAll('input:not([type=hidden])')) i.setAttribute('data-eaa-shadow-filter','1');
                  btn.setAttribute('role','combobox');
                  btn.setAttribute('aria-haspopup','listbox');
                  btn.setAttribute('data-eaa-shadow-select', name);
                  if(needed(host,{by,drawn})) btn.setAttribute('aria-required','true');
                }
              }
            """, default=None)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_adopt_shadow_pickers")

    def _extract_shadow_fields(self) -> list[DetectedField]:
        """Expose open-ShadowRoot controls to the normal ordered field queue.

        The main extractor intentionally uses one in-page JS pass for speed,
        but ``document.querySelectorAll`` cannot cross a ShadowRoot. Playwright
        CSS locators can.  Only controls not already tagged by the main pass are
        added here; they receive the same temporary ``data-eaa-field`` contract
        used by every existing fill/verify method and AI form manifest.
        """
        # NO SHADOW ROOT, NO SHADOW FIELDS. Every shadow tree hangs off an
        # element of the light document, so one pass over it settles the
        # question. Pages without web components -- nearly all of them -- paid
        # four round trips here on every extraction (count, key scan, triage,
        # radio groups) to learn nothing.
        try:
            has_shadow = bool(self._scope.evaluate(
                "() => { for (const el of document.querySelectorAll('*')) "
                "{ if (el.shadowRoot) return true; } return false; }"
            ))
        except Exception:  # noqa: BLE001 - cannot tell means look
            has_shadow = True
        if not has_shadow:
            return []
        self._adopt_shadow_pickers()
        # A RICH-TEXT BOX IS A CONTROL EVERYWHERE ELSE. The light extractor
        # has read `[contenteditable="true"], [role="textbox"]` for a long
        # time; this list did not, so AFAS InSite's only real question --
        # "Waarom ben jij de juiste persoon voor deze functie?", a ProseMirror
        # div inside a shadow root -- was not a field at all. The motivation
        # then went to the one box that WAS extracted: the optional
        # "Informatiebron" picker (where did you see this vacancy).
        selector = (
            'input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="radio"]),'
            'textarea,select,[role="combobox"],[role="checkbox"],'
            '[contenteditable="true"],[role="textbox"]'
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
            triage = list(controls.evaluate_all(deep_script(
                r"""
                els => {
                  // Behind an open modal is not part of this step.
                  const E = window.__EAA;
                  const S = E.surface();
                  return els.slice(0, 350).map(el => {
                    const root = el.getRootNode?.();
                    if (!(root && root.nodeType === 11 && root.host)) return null;
                    if (el.hasAttribute('data-eaa-shadow-filter')) return null;
                    const rect = el.getBoundingClientRect();
                    // A HIDDEN FILE INPUT IN A FORM IS THE UPLOADER'S SHELL.
                    // Manatal draws "Resume *" as a readonly "Select the
                    // attachment" box + Browse over a display:none file input;
                    // the size rule dropped the input, the CV slot was never
                    // seen and the required box was handed to the model.
                    const isFile = el.matches?.('input[type="file"]');
                    if (!(rect.width > 0 && rect.height > 0)) {
                      if (!(isFile && el.closest('form'))) return null;
                    } else if (getComputedStyle(el).visibility === 'hidden') return null;
                    if (S && E.inert(el, S)) return null;
                    // A JOB-PAGE WIDGET IS NOT THE APPLICATION (ABB/Phenom:
                    // the "Create job alert" e-mail box lives in a shadow
                    // root; filled, it made "Apply now" read as the Submit).
                    {
                      const own = [el.id, el.name, el.getAttribute('aria-label'), el.getAttribute('placeholder')].join(' ');
                      if (/job[-_ ]?alert|email[-_ ]?(?:this[-_ ]?)?job|save[-_ ]?job|job[-_ ]?cart|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|talent[-_ ]?community/i.test(own)) return null;
                      let n = el;
                      for (let d = 0; n && d < 10; d++) {
                        n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
                        if (!n || n === document.body) break;
                        const tag = [n.tagName, n.id, String(n.className || '')].join(' ');
                        if (/job[-_]?alert|email[-_]?this[-_]?job|email[-_]?job|save[-_]?job|chatbot|notif(?:y|ied)[-_ ]?(?:me[-_ ]?)?email|talent[-_]?community|jobalert/i.test(tag)) return null;
                        const said = String(n.innerText || '').slice(0, 200);
                        if (/^\s*(?:create (?:a )?job alert|job alerts?|email this job|get notified|stay informed|join our (?:talent )?(?:network|community))/i.test(said)) return null;
                      }
                    }
                    // AN OPTIONAL UI5 SEARCH BOX IS NOT A QUESTION.
                    // SuccessFactors' "Search Skills Input" (placeholder
                    // "Search") adds chips to the skill list the CV filled;
                    // answering it stalled Atlas Copco and K2 (2026-11-25).
                    {
                      const host = root.host;
                      if (/^UI5-/i.test(host.tagName || '') && !el.required
                          && String(el.getAttribute('aria-required') || '').toLowerCase() !== 'true'
                          && !host.hasAttribute('required')
                          && /^\s*search\b/i.test(el.getAttribute('aria-label') || '')
                          && /^\s*search\b/i.test(el.getAttribute('placeholder') || host.getAttribute('placeholder') || '')) return null;
                    }
                    // A RADIX TWIN IS NOT A SECOND QUESTION. Radix draws a
                    // button[role=combobox|checkbox] and a hidden native
                    // select/input beside it; read alone, Currency's select
                    // became "Salary" and the consent box was counted twice.
                    if (el.matches?.('select,input') && el.getAttribute('aria-hidden') === 'true') {
                      const twin = el.previousElementSibling;
                      if (twin && twin.matches('button[role="combobox"],button[role="checkbox"],button[role="radio"],button[role="switch"]')) return null;
                    }
                    // ...and the readonly box beside it only displays the file name.
                    if (!isFile && el.matches?.('input') && el.readOnly) {
                      let n = el.parentElement;
                      for (let d = 0; n && d < 7; d++, n = n.parentElement) {
                        const own = n.querySelectorAll(
                          'input:not([type="hidden"]):not([type="file"]),textarea,select,[role="combobox"]').length;
                        if (own > 1) break;
                        if (n.querySelector('input[type="file"]')) return null;
                      }
                    }
                    return String(el.getAttribute('data-eaa-field') || '');
                  });
                }
                """
            )) or [])
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_extract_shadow_fields")
            triage = []

        # EACH BOX IS FOUND ONCE. nth(i) searched the whole composed tree again
        # for every question about every box: on a 7,300-element UI5 page 20
        # fields took 4.8 s, twice per answer (Turner, 2026-12-27).
        handles: list[Any] = []
        if any(item is not None for item in triage[:count]):
            try:
                handles = list(controls.element_handles())
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_extract_shadow_fields.handles")
            if len(handles) < min(len(triage), count):
                handles = []  # the page moved between the two reads

        seen_prints: dict[str, int] = {}
        # Keys seen or handed out in THIS pass; see "one key, one control".
        claimed_keys: set[str] = set()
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
            # ONE KEY, ONE CONTROL. A tag the page carries twice is not an
            # identity. Measured live on SmartRecruiters after a rerender:
            # #first-name-input and #last-name-input both held "s2", so the
            # Last name write went through `[data-eaa-field="s2"]`.first into
            # First name, and ANSWER-GUARD then "repaired" the two boxes into
            # each other on every pass. The first control in page order keeps
            # the key; a later one is treated as untagged and gets its own.
            if existing and existing in claimed_keys:
                existing = ""
            if existing:
                claimed_keys.add(existing)
            loc = handles[index] if handles else controls.nth(index)
            info = self._shadow_control_info(loc)
            hint = str(info.get("hint") or "").strip()
            # `own` is every identifying attribute joined together. It is
            # useful as a HINT and ruinous as a label, so it is the last
            # resort and the declared name comes first.
            # A STAR IS NOT A QUESTION.
            #
            # SmartRecruiters' screening page wires each question to a <label>
            # that contains only the required marker, so the first candidate
            # resolved to "*" and a required Nationality box reached the model
            # as "Unlabeled required field (text)" -- which no source of truth
            # can answer, so a finished application stopped one click from
            # Submit. Take the first candidate that actually says something.
            label = ""
            fallback = ""
            starred = False
            for candidate in (
                info.get("label"), info.get("declared"), info.get("nearText"),
                info.get("context"), info.get("own"),
            ):
                cleaned = self._clean_label(str(candidate or "").strip()[:500])
                if not cleaned or not re.search(r"[^\W_]", cleaned, re.UNICODE):
                    continue
                # "Please provide your best estimate of ... *": a starred
                # sentence is the question; complaints carry no star.
                starred = len(cleaned) > 30 and str(candidate or "").rstrip().endswith("*")
                if _looks_like_validation_text(cleaned) and not starred:
                    # The site telling us the box is empty is not the question.
                    fallback = fallback or cleaned
                    continue
                label = cleaned
                break
            starred = starred and bool(label)
            label = label or fallback
            try:
                meta = dict(loc.evaluate(
                    r"""
                    el => {
                      const clean=v=>String(v||'').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g,' ').trim();
                      const tag=String(el.tagName||'').toLowerCase();
                      const type=String(el.getAttribute?.('type')||'').toLowerCase();
                      const role=String(el.getAttribute?.('role')||'').toLowerCase();
                      const editable=String(el.getAttribute?.('contenteditable')||'').toLowerCase();
                      let kind='text';
                      if(tag==='textarea') kind='textarea';
                      else if(tag==='select') kind='select';
                      else if(role==='combobox') kind='combobox';
                      // A value-help box is a pick-list (same rule as
                      // extract_fields.js valueHelp): UI5 on SuccessFactors.
                      else if(tag==='input' && ['text','search',''].includes(type)
                        && /^(list|both)$/i.test(el.getAttribute?.('aria-autocomplete')||'')
                        && /^(dialog|true|menu|grid|tree)$/i.test(el.getAttribute?.('aria-haspopup')||'')
                        && (()=>{const host=el.getRootNode?.().host; const box=host||el.parentElement;
                             return !!box && !!box.querySelector('[icon*="arrow" i],[icon*="down" i],[class*="dropdown" i],[class*="arrow" i],[class*="chevron" i]');})()
                      ) kind='combobox';
                      else if(role==='checkbox'||type==='checkbox') kind='checkbox';
                      else if(editable==='true'||role==='textbox') kind='textarea';
                      else if(['email','tel','url','password','number','date','file'].includes(type)) kind=type;
                      // type="phone" is not HTML, but a browser renders it and Manatal uses it.
                      else if(type==='phone'||el.getAttribute?.('autocomplete')==='tel') kind='tel';
                      const options=tag==='select'
                        ? [...el.options].map(o=>clean(o.text||o.label||o.value)).filter(Boolean)
                        : el.hasAttribute('data-eaa-shadow-select')
                          ? [...new Set([...el.getRootNode().querySelectorAll('[role="option"]'),
                              ...(el.getRootNode().host?.querySelectorAll?.('[role="option"]')||[])])]
                              .map(o=>clean(o.textContent||o.getAttribute('aria-label'))).filter(Boolean)
                          : [];
                      let value=clean(el.value||el.getAttribute?.('aria-valuetext')||el.getAttribute?.('data-value')||'');
                      if(!value && el.hasAttribute('data-eaa-shadow-select'))
                      {
                        value=clean(el.getRootNode().querySelector('[role="option"][aria-selected="true"]')?.textContent||'');
                        // Slotted rows: the button shows the chosen one.
                        if(!value){
                          const rows=[...(el.getRootNode().host?.querySelectorAll?.('[role="option"]')||[])];
                          const shown=clean(el.innerText||el.textContent||'');
                          value=clean((rows.find(o=>o.getAttribute('aria-selected')==='true')
                            || rows.find(o=>clean(o.textContent)===shown))?.textContent||'');
                          // ADP drops the rows when the list closes: "Cell" on the
                          // button read as unanswered (Hawaiian Telcom, 2026-12-27).
                          const named=clean(el.querySelector('#selected-label')?.textContent||'');
                          if(!value && named && named===shown && !/^(?:-+|(?:select|choose|please)\b.*)$/i.test(named)) value=named;
                        }
                      }
                      // A multiselect's search box is empty; its answer is its
                      // chips, seven hosts up (Kanz: every chosen row read "",
                      // was "restored", and the rewrite toggled it off).
                      for(let n=el,i=0;!value&&n&&i<12;i++){
                        if(/^spl-multiselect/i.test(String(n.tagName||''))){
                          const chips=[];
                          const walk=(r,d)=>{ if(!r||d>6) return; for(const c of r.querySelectorAll('*')){
                            if(/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(c.className||''))){const t=clean(c.textContent); if(t&&!chips.includes(t)) chips.push(t);}
                            if(c.shadowRoot) walk(c.shadowRoot,d+1);} };
                          walk(n.shadowRoot,0);
                          if(chips.length) value=chips.join('||');
                          break;
                        }
                        n=n.parentElement||(n.getRootNode&&n.getRootNode().host)||null;
                      }
                      // A contenteditable has no .value; what it holds is its text.
                      if(!value && (editable==='true'||role==='textbox')) value=clean(el.innerText||el.textContent||'');
                      if(kind==='checkbox') value=(el.checked||el.getAttribute?.('aria-checked')==='true')?'Yes':'No';
                      if(kind==='file' && el.files?.length) value=[...el.files].map(f=>f.name).join(', ');
                      let valid=true;
                      try{ valid=typeof el.checkValidity==='function' ? el.checkValidity() : el.getAttribute?.('aria-invalid')!=='true'; }catch(_){}
                      // WHAT THE PAGE ITSELF SAYS IS WRONG WITH THIS FIELD.
                      //
                      // checkValidity() only knows the native constraints. A
                      // web-component ATS validates in its own framework and
                      // paints the box red without touching them: on
                      // SmartRecruiters the parsed first name arrived carrying
                      // a combining mark, the page said "This field cannot
                      // contain following characters", and this extractor
                      // reported valid=true / answered=true. The field was
                      // never re-queued and the application went forward with
                      // a name the site refuses.
                      //
                      // The author's own marker is the evidence: aria-invalid
                      // on the control, or an ng-invalid/is-invalid/has-error
                      // class on the control or one of its composed hosts. A
                      // pristine framework control is "invalid" merely because
                      // it is still empty, so only a control the page has
                      // actually judged (touched/dirty) counts.
                      let error='';
                      try{
                        const invalidClass=/(^|[\s_-])(ng-invalid|is-invalid|has-error)([\s_-]|$)/i;
                        const judged=/(^|[\s_-])(ng-touched|ng-dirty|touched|dirty)([\s_-]|$)/i;
                        // Climb only while the node is still THIS control's
                        // own wrapper. An experience card carries ng-invalid
                        // because one of its six inputs is empty; inheriting
                        // that marked the card's parsed Description invalid,
                        // and the engine then overwrote a description the CV
                        // had supplied correctly.
                        const ctrlSel='input:not([type=hidden]):not([type=button]):not([type=submit]),'
                          +'textarea,select,[role=combobox],[role=checkbox]';
                        const owns=node=>{
                          try{
                            return (window.__EAA?.deepQueryWithin?.(node,ctrlSel)||[]).length<=1;
                          }catch(_){ return false; }
                        };
                        let node=el;
                        for(let depth=0;node && depth<4;depth++){
                          if(depth && !owns(node)) break;
                          const cls=String(node.className||'');
                          if(node.getAttribute?.('aria-invalid')==='true') valid=false;
                          if(cls && invalidClass.test(cls) && judged.test(cls)) valid=false;
                          const nroot=node.getRootNode?.();
                          node=node.parentElement || ((nroot && nroot.nodeType===11) ? nroot.host : null);
                        }
                        if(!valid){
                          const vroot=el.getRootNode?.();
                          const scope=((vroot && vroot.nodeType===11 ? vroot.host : el).parentElement) || el;
                          const said=clean(window.__EAA?.deepTextOf?.(scope,400) || scope.innerText || '');
                          const line=said.split(/(?<=[.!?])\s+/).find(part=>
                            /(cannot|invalid|not valid|must |please |required)/i.test(part));
                          if(line) error=line.slice(0,180);
                        }
                      }catch(_){}
                      return {
                        kind,options,value,valid,error,type,
                        required:Boolean(el.required || el.getAttribute?.('aria-required')==='true'),
                        // The author's explicit denial, read separately from
                        // `required` so the star heuristic can be vetoed by it
                        // without changing what a true marker means.
                        required_denied:el.getAttribute?.('aria-required')==='false',
                        name:clean(el.name||el.id||el.getAttribute?.('autocomplete')||''),
                      };
                    }
                    """
                ) or {})
                box = loc.bounding_box() or {}
            except Exception:
                continue
            # THE SECTION LEGEND IS NOT A MARKER ON THIS FIELD.
            #
            # ``hint`` ends with ``section``: the whole surrounding region,
            # up to 700 characters of it. Nearly every ATS opens a section
            # with "Fields marked with * are required.", so the star test
            # matched for every control inside it -- Facebook, X, Website,
            # Company, Office location and a free-text Description all came
            # back required on a live SmartRecruiters form. The engine then
            # demanded an answer for each, and a form the applicant could
            # have submitted in one pass went to the model and then to a
            # human.
            #
            # A star speaks for the control it is written on: its own
            # label, declared name and bounded wrapper -- never the section.
            own_marker = _strip_required_legend(" ".join(
                str(part or "") for part in (
                    label, info.get("declared"), info.get("own"), info.get("context"),
                )
            ))
            # A section that holds exactly one control IS that control's
            # label: "Resume *" over a single file input is the only place
            # that upload is marked required.
            if int(info.get("sectionControls") or 0) <= 1:
                own_marker += " " + _strip_required_legend(str(info.get("section") or ""))
            required = bool(meta.get("required")) or (
                not bool(meta.get("required_denied"))
                and bool(starred or re.search(r"\*|\brequired\b", own_marker, re.I))
            )
            kind = str(meta.get("kind") or "text")
            if not label:
                if not required:
                    continue
                label = f"Unlabeled required field ({kind})"
            key = existing or f"s{index}"
            bump = 0
            while not existing and key in used_shadow_keys:
                bump += 1
                key = f"s-new-{index}-{bump}"
            used_shadow_keys.add(key)
            claimed_keys.add(key)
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
            # Two rows, two identities: UI5 gives every inner input the same
            # id and each row's box the same label ("Language"), so row 2 and 3
            # read as row 1 and all three went out Turkish (Ryanair).
            seen_prints[fingerprint] = seen_prints.get(fingerprint, 0) + 1
            if seen_prints[fingerprint] > 1:
                fingerprint = stable_hash(fingerprint, f"row-{seen_prints[fingerprint]}")
            result.append(DetectedField(
                key=key,
                fingerprint=fingerprint,
                kind=kind,  # type: ignore[arg-type]
                label=label,
                options=_rows_really_read(kind, meta.get("options", []), str(meta.get("value") or "")),
                required=required,
                value=str(meta.get("value") or ""),
                input_type=str(meta.get("type") or ""),
                valid=bool(meta.get("valid", True)),
                error=str(meta.get("error") or ("" if bool(meta.get("valid", True)) else "invalid value")),
                context_text=hint[:1400],
                top=float(box.get("y", 0.0) or 0.0),
                frame_url=str(getattr(self._scope, "url", self.page.url) or ""),
                # SmartRecruiters' <spl-multiselect-autocomplete> takes chips;
                # read as one select, each re-click toggled the row off and
                # Bosch's required question never held (2026-11-10).
                multiple=kind in {"combobox", "select"} and _shadow_multi(loc),
            ))
        result.extend(self._extract_shadow_radio_groups())
        result.sort(key=lambda item: item.top)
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
    def _repair_range_second_half(fields: list[DetectedField]) -> list[DetectedField]:
        """A box named only by a range word takes its partner's name.

        Paylocity: "Salary Range [76000] to [ ]". The second box was called
        "to", no rule knew it, and the model put 65000 under a 76000 floor.
        Named "Salary Range (max)" it is the salary question again.
        """
        connectors = {"to", "bis", "max", "maximum", "a", "hasta", "ate", "tot", "-"}
        out = list(fields)
        for index in range(1, len(out)):
            field, prev = out[index], out[index - 1]
            if normalize_text(field.label) not in connectors and str(field.label).strip() not in {"-", "–"}:
                continue
            if field.kind != prev.kind or abs(float(field.top or 0) - float(prev.top or 0)) > 30:
                continue
            # A date "To" beside "From" is the END date, its own role in a
            # history row: Dstny's became "From (max)" and got the start date.
            if field.kind == "date":
                continue
            base = re.sub(r"\s*\((?:min|minimum)\)\s*$", "", str(prev.label or "")).strip()
            if base and normalize_text(base) not in connectors:
                out[index] = replace(field, label=f"{base} (max)")
        return out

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
            # With the deep-DOM prelude, so the script can ask which modal
            # owns the page (js/deep_dom.js, surface()).
            # The shared button vocabulary goes in with the script, so the
            # page scan and action_words cannot drift apart.
            from ..action_words import (
                apply_entry_alternation,
                application_send_alternation,
                final_alternation,
                sign_in_alternation,
            )
            rows = self._scope.evaluate(
                deep_script(_browser_script("extract_fields.js").strip().rstrip(";")),
                {
                    "sends": application_send_alternation(),
                    "finals": final_alternation() + "|" + apply_entry_alternation(),
                    "signin": sign_in_alternation(),
                },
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
            # THE LABEL AND THE FIELD'S OWN ERROR SAY "REQUIRED" TOO. Hamburg
            # Wasser's "Schwerbehinderung/Gleichstellung (Pflichtfeld)" had no
            # required attribute; skipped as optional, the page answered "ist
            # ein Pflichtfeld" and Submit was pressed three times.
            if not required and _REQUIRED_MARK_RX.search(
                f"{row.get('label', '')}\n{row.get('error', '')}"
            ):
                required = True
            context = str(row.get("context_text", ""))
            # TALEO WRITES "Required" RIGHT AFTER THE QUESTION, in its own
            # span: "1. Gender: . Required | - Prefer not to say Male ...".
            # The control carries no marker (Cognizant, 2026-11-20).
            own_label = str(row.get("label", "")).strip()
            if not required and len(own_label) >= 3 and re.search(
                re.escape(own_label) + r"[\s.:*]{0,6}(?:required|mandatory|obligatoire|erforderlich|pflichtfeld)\b",
                context, re.I,
            ):
                required = True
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
            # THE SIGNATURE DATE'S PARTS ARE NAMED BY THEIR ID (Workday CC-305
            # "dateSignedOn-dateSectionMonth"): read as "Month" alone the
            # birth month 07 went into it (Semtech, 2026-11-20).
            signed = re.search(r"(?i)(?:datesignedon|signedon|signaturedate|datesigned)(?:datesection)?(month|day|year)",
                               re.sub(r"[^A-Za-z]", "", str(row.get("dom_id", ""))))
            if signed:
                label = f"Signature Date ({signed.group(1).capitalize()})"
            # SuccessFactors reads its mask and widget into the name: "...
            # available for employment DD/MM/YYYY datePicker" is a date box.
            masked = re.search(r"(?i)\s*\b(?:dd|mm)[/.-](?:mm|dd)[/.-]yyyy\s+date ?picker\s*$", label)
            if masked and kind == "text":
                label, kind = label[:masked.start()].strip() or label, "date"
                row = {**row, "kind": kind}
            # A date box that writes "Start Date" / "End Date" in itself: Alibaba
            # Cloud captions the pair "Period" once, the second box took the
            # "Title" above it and got the job title (2026-12-27).
            own_date = re.fullmatch(r"(?i)\W*(start|end) date\W*", str(row.get("placeholder", "") or ""))
            if own_date and kind == "date" and not re.search(r"(?i)\b(?:date|start|end|from|to|birth)\b", label):
                label = f"{own_date.group(1).capitalize()} Date"
            # "Company" / "Title" ARE THE PRESENT JOB'S when the id says so
            # (SuccessFactors "currentCompany" / "currentTitle"): Alstom got
            # "Alstom" and "Mr" (2026-12-12).
            current = re.search(r"current(Company|Employer|Title|JobTitle|Position)$", str(row.get("dom_id", "")))
            if current and re.fullmatch(r"(?i)\W*(?:company|employer|(?:job )?title|position)\W*", label):
                label = "Current Company" if current.group(1) in {"Company", "Employer"} else "Current Job Title"
            birth_part = "" if signed else _birth_date_part(str(row.get("dom_id", "")))
            if birth_part:
                # Allibo's day inherited the neighbouring phone label; its
                # year inherited the month menu. The owning ID is explicit.
                label = f"Date of Birth ({birth_part})"
                kind = "select" if row.get("kind") == "select" else (
                    "number" if row.get("input_type") == "number" else "text"
                )
                row = {**row, "kind": kind}
            # type=tel only asks for a keypad. A box that names a salary or a
            # count is a number: as "tel" it took the phone's receipt key, its
            # format retries and the profile number (Hibob Desired salary).
            split_hint = re.sub(r"([a-z])([A-Z])", r"\1 \2", semantic_hint)
            if kind == "tel" and label != "Phone Number" and self._NUMERIC_NOT_PHONE_RX.search(
                normalize_text(label) + " " + normalize_text(split_hint)
            ):
                kind = "text"
                row = {**row, "kind": kind}
            # A QUESTION IN A KEYPAD BOX IS STILL THE QUESTION. Ashby (Alt, 2026-12-28):
            # "What's your connection to trading cards ... the Alt mobile app" is
            # type=tel and was answered with the phone number.
            if kind == "tel" and len(label) > 80 and "?" in label and not re.search(
                r"(?i)\b(?:phone|telephone|contact|mobile|cell\w*|whatsapp)\W+(?:phone\W+)?(?:number|no|#)|\b(?:call|reach|text) you\b"
                r"|telefon|t[eé]l[eé]phone|tel[eé]fono", label
            ):
                kind = "text"
                row = {**row, "kind": kind}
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
                    # The site itself asked for it ("Please provide an answer to question 2").
                    required=required or str(row.get("error", "")).casefold().startswith("please provide an answer"),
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
            # A CHOICE'S VALUE IS ITS OPTION, NOT THE QUESTION. Workable names
            # each radio by "<question> <option>" (aria-labelledby); the value
            # read "Do you have a valid working permit for Italy? NO" and the
            # legal gate took the question's own words as a claim (Sécheron).
            _opts = [str(item) for item in row.get("options", []) if str(item).strip()]
            _val = normalize_text(str(row.get("value", "")))
            _lab = normalize_text(label)
            if _opts and _lab and kind_key in {"radio", "select", "combobox"} and _val.startswith(_lab):
                _rest = _val[len(_lab):].strip()
                _hit = next((o for o in _opts if normalize_text(o) == _rest), "")
                if _hit:
                    row = {**row, "value": _hit}
            result.append(
                DetectedField(
                    key=str(row.get("key", "")),
                    fingerprint=fingerprint,
                    kind=str(row.get("kind", "text")),  # type: ignore[arg-type]
                    label=label,
                    options=[str(item) for item in row.get("options", []) if str(item).strip()],
                    # The site itself asked for it ("Please provide an answer to question 2").
                    required=required or str(row.get("error", "")).casefold().startswith("please provide an answer"),
                    value=str(row.get("value", "")),
                    valid=bool(row.get("valid", True)),
                    error=str(row.get("error", "")),
                    context_text=context,
                    top=float(row.get("top", 0)),
                    frame_url=getattr(self._scope, "url", self.page.url),
                    dom_id=str(row.get("dom_id", "") or "")[:160],
                    accept=str(row.get("accept", "") or "")[:400],
                    input_type=str(row.get("input_type", "") or "")[:40],
                    placeholder=str(row.get("placeholder", "") or "")[:80],
                    default_selection=bool(row.get("default_selection")),
                    multiple=bool(row.get("multiple")),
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
        # ONE LAST SIEVE FOR THE JOB PAGE'S OWN WIDGETS, whichever pass found
        # them (ABB/Phenom: "Save ... to job cart" came through the checkbox
        # pass, "notifiedEmail" through another; each made "Apply now" read
        # as the final Submit of a two-field "application").
        result = [
            field for field in result
            if not self._JOB_PAGE_WIDGET_RX.search(str(field.dom_id or ""))
            # A REQUIRED question that names the talent community is a
            # question of the application (ASML Workday: "join the ASML
            # Global Talent Community ... Yes/No*" was sieved out, and Save
            # and Continue was pressed three times into it).
            and (field.required or not self._JOB_PAGE_WIDGET_RX.search(str(field.label or "")))
            # Avature's hidden template row ("42346-7-sample"): Siemens'
            # "Is current study?" blocked Next in three jobs (2026-10-31).
            and not re.search(r"[-_]sample$", str(field.dom_id or ""))
            # A LIST OF SECTIONS WITH THEIR COUNTS IS A MENU. Eightfold's
            # "Profile Information" reads "About 0 item(s) / Skills 146 item(s)
            # / Experience 3 item(s)"; answered as a question it opened "Review
            # your information" over the form, which then looked empty
            # (SLB, Infineon, 2026-12-25).
            and not (len(field.options or []) >= 2 and all(
                re.search(r"\b\d+\s+items?(?:\(s\))?\s*$", str(option), re.I) for option in field.options))
        ]
        result = self._drop_help_search(self._drop_job_alert_card(result))
        result.sort(key=lambda field: float(field.top or 0.0))
        result = self._dial_before_number(result)
        # Paylocity's address block abroad says "Locality" and "Administrative
        # Area": no rule knew them, the models took 40 s and Goodwill stopped.
        for box in result:
            plain = re.sub(r"[^a-z ]", "", str(box.label or "").casefold().replace("required", "")).strip()
            if plain in {"locality", "administrative area"} and box.kind in {"text", "combobox", "select"}:
                box.label = "City" if plain == "locality" else "Province / State"
        # "Salary Range [ ] to [ ]": the second box is named only "to" and got a
        # motivation sentence (Paylocity Ambrell, 2026-12-23).
        for pos, box in enumerate(result):
            if box.kind in {"text", "number"} and re.fullmatch(r"(?i)\W*(?:to|from|bis|von|max(?:imum)?|min(?:imum)?)\W*", str(box.label or "")):
                pay = next((f for f in (result[pos - 1:pos] + result[pos + 1:pos + 2]) if f.kind in {"text", "number"} and re.search(
                    r"(?i)\b(?:salary|compensation|pay|gehalt\w*|wage)\b", str(f.label or ""))), None)
                if pay is not None:
                    box.label = f"{str(pay.label).strip(' *:')} (maximum)" if re.search(
                        r"(?i)to|bis|max", str(box.label)) else f"{str(pay.label).strip(' *:')} (minimum)"
        # "Name / Contact Number / Years Known" three times is a list of
        # referees: the applicant's own name was written as each of them
        # (Supermicro). The person who is KNOWN for years is somebody else.
        for pos, box in enumerate(result):
            if re.match(r"(?i)\W*(?:(?:relation(?:ship)?\s*(?:&|and|/|,)\s*)?years? known|how long have you known|known since)\b", str(box.label or "")):
                for other in result[max(0, pos - 5):pos][::-1]:
                    if re.match(r"(?i)\W*(?:referee|years? known)", str(other.label or "")):
                        break
                    if not re.match(r"(?i)\W*(?:full |first |last )?name\b|\W*(?:contact|phone|e-?mail|company|employer|title|occupation|relation|address)", str(other.label or "")):
                        break
                    other.label = f"Referee {str(other.label).strip()}"
                box.label = f"Referee {str(box.label).strip()}"
        # A writing box named after the radio question ABOVE it (or its last row,
        # "No") while its own block asks something else: the block is right
        # (Paylocity "Please list persons ... we may contact", 2026-12-26).
        for above, box in zip(result, result[1:]):
            own = " ".join(str(box.context_text or "").split())
            said = normalize_text(re.sub(r"\([^)]*\)", " ", str(box.label or "")))
            if box.kind not in {"text", "textarea"} or above.kind != "radio" or not said or not 15 <= len(own) <= 700:
                continue
            before = normalize_text(re.sub(r"\([^)]*\)", " ", str(above.label or "")))
            if (said in {"yes", "no"} or before.startswith(said)) and said not in (
                    normalize_text(own) if said not in {"yes", "no"} else ""):
                box.label = re.sub(r"\s*(?:\(required\)|\*)\s*$", "", own, flags=re.I)
        # A second "First Name ... Relationship" further down is somebody else:
        # the applicant went out as their own referee (Dayforce, 2026-12-26).
        names = [pos for pos, box in enumerate(result) if re.fullmatch(r"(?i)\W*(?:first|full) name\W*", str(box.label or ""))]
        for pos, box in enumerate(result):
            if not re.fullmatch(r"(?i)\W*relationship(?: to (?:you|applicant|candidate))?\W*", str(box.label or "")):
                continue
            opened = max((n for n in names if n < pos), default=None)
            if opened is None or opened == names[0] or pos - opened > 9:
                continue
            for other in result[opened:pos + 8]:
                if other is not result[opened] and re.fullmatch(r"(?i)\W*(?:first|full) name\W*", str(other.label or "")):
                    break
                if other.kind not in {"text", "email", "tel", "combobox", "select", "textarea"} or not re.match(
                        r"(?i)\W*(?:(?:first|middle|last|full) name|position|(?:job )?title|relationship|e-?mail|company|employer|occupation|years? known"
                        r"|(?:business |mobile |home |work |cell )?(?:phone|telephone)|address|city)\b", str(other.label or "")):
                    break
                other.label = f"Referee {str(other.label).strip()}"
        # "Security Question #1 / Answer" three times (Dayforce sign-up): each
        # answer is named after its question, and is a secret like a password.
        for asked, box in zip(result, result[1:]):
            if box.kind == "text" and re.fullmatch(r"(?i)\W*(?:your )?answer\W*", str(box.label or "")) \
                    and re.match(r"(?i)\W*security question\b", str(asked.label or "")):
                box.label, box.kind = f"Answer to {str(asked.label).strip(' *')}", "password"
        with obs.timed("dom.extract_fields.repair", warn_ms=250):
            result = self._repair_name_pair_semantics(result)
            result = self._repair_option_semantics(result)
            result = self._repair_compound_pair_labels(result)
            result = self._repair_split_date_semantics(result)
            result = self._repair_range_second_half(result)
            final = self._apply_persisted_file_evidence(result)
        if signature is not None:
            # Re-read the signature AFTER extraction: tagging nodes is itself a
            # DOM write, so the post-extraction state is what the next call is
            # compared against.
            self._extract_cache = (self._dom_signature(), final)
        return [self._copy_field(item) for item in final]

    @staticmethod
    def _dial_before_number(fields: list[DetectedField]) -> list[DetectedField]:
        """The country code is answered before the number beside it.

        Dayforce draws the code a pixel lower than its number box: the number
        was typed first, "Mobile Phone number is invalid" stopped the job, and
        the empty code box was never reached (Viant, 2026-12-25).
        """
        first = next((i for i, f in enumerate(fields) if f.kind == "tel"), None)
        if first is None:
            return fields
        top = float(fields[first].top or 0.0)
        dials = [f for f in fields[first + 1:] if f.kind in {"select", "combobox"}
                 and re.search(r"(?i)\bdial(?:l?ing)?\b.{0,12}\b(?:code|country)\b|\bcountry (?:phone )?code\b", str(f.label or ""))
                 and abs(float(f.top or 0.0) - top) <= 60]
        if not dials:
            return fields
        moved = {id(f) for f in dials}
        return [*fields[:first], *dials, *(f for f in fields[first:] if id(f) not in moved)]

    def _drop_help_search(self, fields: list[DetectedField]) -> list[DetectedField]:
        """isolved's bar "Need Help? Search the Help Content [Go] [Common Job
        Questions]" is no question: "Go" was pressed instead of "Proceed to
        Next Step" and the run ended on a help site (2026-12-27)."""
        asks = re.compile(r"(?i)\bsearch (?:the |our )?(?:faqs?|help|knowledge ?base|support)\b|\bneed help\b")
        found = [f for f in fields if f.key and not f.required and f.kind in {"text", "combobox", "search"}
                 and asks.search(f"{f.label} {f.context_text or ''}"[:300]) and len(str(f.label or "")) < 60]
        dropped = set()
        for field in found:
            try:
                if self._scope.evaluate(r"""key => {
                  const el = document.querySelector(`[data-eaa-field="${CSS.escape(key)}"]`);
                  if (!el || !/search (the |our )?(faq|help|knowledge|support)|need help/i.test([el.placeholder, el.getAttribute('aria-label'), el.title].join(' '))) return false;
                  let card = el;
                  for (let n = el.parentElement, d = 0; n && d < 5; d += 1, n = n.parentElement) {
                    if (n.querySelectorAll('input:not([type=hidden]),select,textarea').length > 1 || n === document.body) break;
                    if ((n.innerText || '').length > 200) break;
                    card = n;
                  }
                  card.setAttribute('data-eaa-other-card', '1');
                  return true;
                }""", field.key):
                    dropped.add(id(field))
            except Exception as _obs_exc:  # noqa: BLE001 - cannot tell means keep
                obs.swallowed(_obs_exc, "_drop_help_search")
        return [f for f in fields if id(f) not in dropped] if dropped else fields

    def _drop_job_alert_card(self, fields: list[DetectedField]) -> list[DetectedField]:
        """A job-alert card beside the application is not the application.

        Ben Machine (PrevueAPS): Refer.io's "Sign Up For Job Alerts!" card
        (name / email / postcode / terms + "Send Me Jobs") was filled while the
        application's own email step stayed empty, and Continue was pressed
        on nothing (2026-12-21). The card's title is a plain div, so the
        field's context never carried it: the card is read from the page.
        """
        optional = [f.key for f in fields if not f.required and f.key]
        if not optional:
            return fields
        try:
            alert_keys = set(self._scope.evaluate(
                r"""
                keys => {
                  const rx=/\b(?:sign up for|subscribe to|get|receive|create) (?:our |new |a )?job alerts?\b|\bsend me (?:jobs|similar jobs|job alerts)\b/i;
                  if(!rx.test(document.body.innerText||'')) return [];
                  const out=[];
                  for(const key of keys){
                    const el=document.querySelector(`[data-eaa-field="${CSS.escape(key)}"]`);
                    if(!el) continue;
                    for(let n=el.parentElement,d=0;n&&d<8;n=n.parentElement,d++){
                      const ctl=n.querySelectorAll('input:not([type=hidden]),select,textarea').length;
                      if(ctl>8 || n.querySelector('input[type=file]')) break;
                      if([...n.querySelectorAll('button,input[type=submit],[role=button]')].some(b=>/^\s*(?:continue|next|apply|submit|weiter|bewerben)\b/i.test(b.innerText||b.value||''))) break;
                      if(rx.test((n.innerText||'').slice(0,600))){
                        // Every other reader (contact rescue, consents, the form's
                        // button) leaves this card alone too (Georgia, 2026-12-27).
                        n.setAttribute('data-eaa-other-card','1'); out.push(key); break; }
                    }
                  }
                  return out;
                }
                """,
                optional,
            ) or [])
        except Exception:  # noqa: BLE001 - cannot tell means keep
            return fields
        if not alert_keys:
            return fields
        print(f"      [JOB-ALERT] iş alarmı kartı alanları atlandı: {len(alert_keys)}")
        return [f for f in fields if f.key not in alert_keys]

    @staticmethod
    def _repair_name_pair_semantics(
        fields: list[DetectedField],
    ) -> list[DetectedField]:
        """Disambiguate legacy forms that label first-name simply ``Name``.

        If a separate Last Name/Surname field exists and there is no explicit
        First Name field, a preceding generic Name/Full Name control is almost
        certainly the given-name field.  This prevents ``Zoe Sample`` from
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

    #: "PLZ, Ort" over two boxes: the first box is the first word's.
    _PAIR_LABEL_RX = re.compile(
        r"^\s*(plz|postleitzahl|zip(?: code)?|postal code|postcode|code postal|cp|c\.p\.|cap|postcode)"
        r"\s*[,/&+]\s*(ort|stadt|wohnort|city|town|ville|ciudad|localidad|citt[aà]|plaats|woonplaats)\s*\*?\s*$",
        re.I,
    )

    @classmethod
    def _repair_compound_pair_labels(cls, fields: list[DetectedField]) -> list[DetectedField]:
        """Two boxes under one "PLZ, Ort" caption are Postal Code, then City.

        BWI (concludis): both boxes were "PLZ, Ort" and both got 34000, so the
        city said "34000" and the job stalled on the city check.
        """
        for index in range(len(fields) - 1):
            first, second = fields[index], fields[index + 1]
            if first.kind != "text" or second.kind != "text":
                continue
            if first.label != second.label or not cls._PAIR_LABEL_RX.match(str(first.label or "")):
                continue
            first.label, second.label = "Postal Code", "City"
            first.fingerprint = stable_hash(first.fingerprint, "pair-postal")
            second.fingerprint = stable_hash(second.fingerprint, "pair-city")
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

    @staticmethod
    def _repair_split_date_semantics(
        fields: list[DetectedField],
    ) -> list[DetectedField]:
        """Adjacent Day / Month / Year lists are the parts of ONE date question.

        reteinformaticalavoro.it writes "Data di nascita *" as three native
        selects: Giorno 01-31, Mese Gen..Dic, Anno 2025..1955. Day and month
        were extracted with the date's label and required; the year took its
        label from a geometric neighbour -- the uploaded CV, "Caricato
        Candidate_CV.pdf" -- and came out optional, so nothing read it as a
        piece of the applicant's birth date.

        A label is text the page put nearby; the OPTIONS are what the control
        is. Every part takes the label its siblings agree on, records its part
        in ``date_part`` and is required when any part is. Parts that all name
        themselves ("Start month" / "Start year") keep their own labels.
        """
        parts = [
            _date_part_of_options(field.options)
            if field.kind in {"select", "combobox"} and field.options else ""
            for field in fields
        ]
        own_words = {
            part: {normalize_text(word) for word in words}
            for part, words in FormEngineConstants._DATE_SECTION_WORDS.items()
        }

        def names_itself(field: DetectedField, part: str) -> bool:
            return bool(set(normalize_text(field.label).split()) & own_words[part])

        groups_by_label: dict[str, int] = {}
        start = 0
        while start < len(fields):
            if not parts[start]:
                start += 1
                continue
            group = [start]
            end = start + 1
            # Parts of one date share a row or stack right under each other.
            while (
                end < len(fields)
                and parts[end]
                and parts[end] not in {parts[i] for i in group}
                and abs(float(fields[end].top or 0.0) - float(fields[group[-1]].top or 0.0)) <= 120
            ):
                group.append(end)
                end += 1
            start = end
            members = [(fields[i], parts[i]) for i in group]
            if len(members) < 2 or "month" not in {part for _, part in members}:
                continue
            required = any(field.required for field, _ in members)
            candidates = [
                field.label for field, part in members
                if field.label.strip() and not names_itself(field, part)
            ]
            label = ""
            if candidates:
                votes: dict[str, int] = {}
                for text in candidates:
                    votes[normalize_text(text)] = votes.get(normalize_text(text), 0) + 1
                # The label most parts agree on; a tie goes to the first part,
                # which is where a page writes its question.
                label = max(candidates, key=lambda text: votes[normalize_text(text)])
            occurrence = 0
            if label:
                occurrence = groups_by_label.get(normalize_text(label), 0)
                groups_by_label[normalize_text(label)] = occurrence + 1
            for field, part in members:
                field.date_part = part
                field.required = required
                if label:
                    field.label = label
                    # The year's old label was the upload beside it and changed
                    # with the upload; the date's own label does not.
                    field.fingerprint = stable_hash(
                        normalize_text(label), part, field.kind, str(occurrence), "split-date",
                    )
        # "PREFIX" IN FRONT OF THE FIRST NAME IS MR/MS, not a dial code: EY's
        # title list was searched for +90 until the job ran out of time.
        for box, following in zip(fields, fields[1:]):
            if re.fullmatch(r"(?i)\W*(?:name )?prefix\W*", str(box.label or "")) and re.search(
                r"(?i)\b(?:first|given|legal|full|last|sur) ?-?name\b|\bfirst name\b", str(following.label or "")
            ):
                box.label = "Salutation (Mr/Ms)"
        return fields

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
        german_name = german_profile_name_kind(raw)
        if german_name:
            return {"full_name": "Full Name", "first_name": "First Name", "last_name": "Last Name"}[german_name]
        # A BOX THAT SAYS "Suffix" IS NOT THE SURNAME whatever its name is:
        # STERIS' (Phenom) name="lastName" box got the surname (2026-12-25).
        if re.fullmatch(r"(?:(?:name|generational) )?suffix", raw_n.strip(" *:")):
            return raw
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

        def from_hint(source: str | None = None) -> str:
            # "Country/Region" is ONE word pair and it means the country.
            # SuccessFactors' dial-code select is labelled "Country/Region
            # Code:"; the "region" rule below outranks "country", so it became
            # "Province / State", was answered "Istanbul" against 246 rows of
            # "Türkiye (+90)", and stopped Capgemini's registration for a human
            # (4 such stops in ten days of runs).
            base = hint_n if source is None else normalize_text(source)
            padded = f" {re.sub(r'country(?:[ /-]*|\s+(?:or|and)\s+)region', 'country', base)} "
            rules = (
                (("confirmemail", "confirm email", "repeatemail", "repeat email",
                  "retype email", "email repeated", "email confirmation"), "Email"),
                # Full name BEFORE its halves: "fullname" contains "lname", and
                # MailerMen's name="fullName" box came out "Last Name" -- the
                # applicant's surname alone would have gone in. "imię i
                # nazwisko" likewise contains "imie" and read as First Name.
                (("fullname", "full name", "applicant name", "candidate name",
                  "imie i nazwisko", "imię i nazwisko",
                  # Ashby's "First and Last name." is one box for both.
                  "first and last name", "first & last name", "first name and last name",
                  "first name and surname", "name and surname", "vor und nachname",
                  "nome e cognome", "nombre y apellido",
                  # Meco (awsm): "Volledige naam (Voornaam + Achternaam)" is
                  # one box; read as "Last Name" it got the surname alone and
                  # the run looped on a value the site kept as "Zoe".
                  "volledige naam", "voornaam achternaam", "vollstandiger name",
                  "vollständiger name", "nom complet", "prenom nom", "nombre completo",
                  "nome completo", "ad soyad"), "Full Name"),
                # The Dutch surname particle ("van", "de") is not the surname:
                # Dunea's name="last_name_prefix" (Tussenvoegsel) got "Sample".
                (("tussenvoegsel", "voorvoegsel", "last name prefix", "lastname prefix",
                  "name prefix", "middle name", "middlename"), "Middle Name"),
                (("firstname", "first name", "givenname", "given name", "forename", "fore name", "fname",
                  "imie", "imię", "vorname", "prenom", "prénom"), "First Name"),
                (("lastname", "last name", "surname", "familyname", "family name",
                  "lname", "nazwisko", "nachname", "achternaam", "cognome", "apellido"), "Last Name"),
                (("email", "e mail", "mailaddress", "mail address", "adres e mail",
                  "adres email"), "Email"),
                (("phone", "telephone", "mobile", "tel", "numer telefonu",
                  "telefon komorkowy", "telefon komórkowy"), "Phone Number"),
                (("nationality", "citizenship"), "Nationality"),
                (("countryofresidence", "country of residence", "residencecountry"), "Country of Residence"),
                (("postal", "postcode", "zipcode", "zip code"), "Postal Code"),
                (("province", "state", "region"), "Province / State"),
                (("city", "town", "miasto", "stadt", "ville", "citta", "ciudad"), "City"),
                # The second and third address lines are not the street:
                # Oracle's "Address Line 2/3" (autocomplete=address-line2)
                # were both renamed "Address" and got "Istanbul" typed in.
                (("addressline2", "address line2", "address line 2", "address2"), "Address Line 2"),
                (("addressline3", "address line3", "address line 3", "address3"), "Address Line 3"),
                (("street", "addressline", "address line", "streetaddress"), "Address"),
                (("country",), "Country"),
                (("linkedin",), "LinkedIn URL"),
                (("website", "portfolio", "homepage"), "Website / Portfolio"),
            )
            for markers, value in rules:
                # Coveto's name="bw_titel" (Titel / academic title) contains
                # "tel". Short abbreviations must be whole tokens, otherwise
                # a non-phone field receives the applicant's phone number.
                # Longer markers match from a word's START: JazzHR's
                # "Race/Ethnicity" contains "city", was renamed City and kept
                # its preselected "Decline to answer". camelCase ids are split
                # above, and compound ids have their own markers ("firstname").
                if any(
                    (f" {normalize_text(marker)} " in padded)
                    if len(normalize_text(marker)) <= 3
                    else (f" {normalize_text(marker)}" in padded)
                    for marker in markers
                ):
                    # One box for the whole address names its parts: "...including
                    # street address, city, state, and ZIP code" (Morgan Corp).
                    if value in {"Postal Code", "Province / State", "City", "Address"} and re.search(
                            r"\bstreet\b", padded) and re.search(r"\b(?:zip|postal|post) ?code\b", padded) and re.search(r"\bcity\b", padded):
                        continue
                    # "...your current city, region/state/province, and country
                    # including zip code" is one box for all of them; renamed
                    # Postal Code it got the number alone (Breezy, 2026-12-27).
                    if value in {"Postal Code", "Province / State", "City", "Country"} and re.search(
                            r"\b(?:zip|postal|post) ?code\b", padded) and re.search(
                            r"\bcity\b", padded) and re.search(r"\bcountry\b", padded):
                        continue
                    if value == "Country" and any(x in base for x in ("phone", "dial", "calling", "prefix")):
                        continue
                    # "Your current location (city and country)" asks for both;
                    # renamed City it got "Istanbul" alone (Deloitte).
                    if value in {"City", "Country"} and re.search(r"\bcity (?:and|or|,) ?country\b|\bcity country\b", padded):
                        continue
                    # "Please state your gender:" uses the verb. Ericsson's
                    # (SuccessFactors) gender list became "Province / State",
                    # was typed "Istanbul" three times and stopped the run.
                    if value == "Province / State" and re.search(
                            r" state (?:your|the|whether|if|which|what|how|any|all|why|when|where) ", padded):
                        continue
                    # "Statement" is not a state: IMC's required "Privacy
                    # Statement" (I Agree) was renamed Province / State and
                    # typed "Istanbul" until the job stopped (2026-11-10).
                    #
                    # Nor is "United States": Workday puts the chosen row in
                    # the list's name, "Ethnicity White (Not Hispanic or
                    # Latino) (United States of America)". Ethnicity became
                    # Province / State and the run stopped on it (Amentum,
                    # Marmon, Salesforce, 2026-12-24).
                    if value == "Province / State" and not re.search(
                            r" (?:province\w*|states?|regions?|bundesland|provincia|estado) ",
                            padded.replace(" united states ", " ")):
                        continue
                    # "Other nationality" is a second one, and "If the present
                    # nationality is different ..., provide an explanation" is a
                    # condition: renamed "Nationality", both got "Turkey" (NSPA).
                    if value == "Nationality" and re.search(
                            r" (?:other|second|additional|dual|further|former|previous|if|explain|explanation) ", padded):
                        continue
                    # A LOCATION BOX UNDER "LinkedIn profile" IS STILL THE
                    # LOCATION. cezanneHR's <input id="location"> (label
                    # for="name", so no label) took "linkedin" from the box
                    # above, was renamed "LinkedIn URL" and got the URL; its
                    # place search said "No results found" (x3, 2026-11-06).
                    if value in {"LinkedIn URL", "Website / Portfolio"} and re.search(
                            r"\b(location|city|town|address|wohnort|standort|ville|ciudad|localit\w*)\b",
                            f"{raw_n} {normalize_text(context or '')[:60]}"):
                        continue
                    # A LIST IS NOT A TYPED IDENTITY. UniCredit's "Preferred
                    # language of your communication-emails" <select> (English
                    # / Romanian) became "Email" and stopped the registration.
                    # Nor is an upload: sage.hr's CV box (label "Click to upload
                    # \"CV\" or drag it here") became "First Name" and the run
                    # stopped on a name field that only took files.
                    if value in {"Email", "First Name", "Last Name", "Full Name", "Phone Number"} and kind in {
                        "select", "radio", "checkbox", "checkbox_group", "file",
                    }:
                        continue
                    # An extension is not the number: Sanofi's "Phone
                    # Extension" was renamed Phone Number and took it.
                    if value == "Phone Number" and any(
                        f" {x}" in padded for x in ("extension", "ext ", "durchwahl", "dahili", "poste")
                    ):
                        return ""
                    # "phonetic spelling" of a name starts with "phone":
                    # Vision33's pronunciation question took the number.
                    if value == "Phone Number" and " phonetic" in padded and not re.search(
                        r" (?:tele)?phone(?: number| no|number)? ", padded
                    ):
                        continue
                    return value
            if kind == "email":
                return "Email"
            if kind == "tel" and not FormEngineConstants._NUMERIC_NOT_PHONE_RX.search(f"{raw_n} {base}"):
                return "Phone Number"
            if kind == "url":
                return "Website / URL"
            return ""

        hinted = from_hint()
        # A TICK BOX IS NOT A PROFILE INPUT. Umantis' "Wie sind Sie auf uns
        # aufmerksam geworden?" lists sources as checkboxes; their semantic
        # hint said "linkedin"/"website", so the LinkedIn box was renamed "LinkedIn URL",
        # got the profile URL typed at it, and ANSWER-GUARD rewrote the real
        # URL box three times chasing the box's empty value. The shape of the
        # control beats the words in its attributes.
        if kind in {"checkbox", "radio", "checkbox_group"} and raw:
            hinted = ""
        # A SENTENCE IS NOT A NAME FOR A PROFILE BOX. ADP's "1b) If YES, list
        # each crime, ... and the city and state where the court is located. If
        # NO, enter N/A" became "City": the applicant's city was sent as a
        # conviction, twice on one form (2026-12-27).
        if hinted and len(raw_n.split()) > 8 and (kind == "textarea" or re.search(
                r"\bif (?:yes|no|so|not|applicable|you answered)\b|\benter n/?\s?a\b", raw_n)):
            hinted = ""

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
            # Taleo's Place of Residence is Country / State/Province / Region;
            # renamed "Province / State", Region was answered "Not Specified"
            # and the page refused it ("select ALL possible values").
            "region": "Region", "district": "District", "county": "County",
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
        if explicit_question and kind in {"select", "combobox", "radio", "checkbox_group"}:
            # Choice questions about Email/Phone are not identity inputs.
            # The visible question must also survive long consent boilerplate.
            return raw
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
        # A SENTENCE OVER A PICK-LIST IS ITS QUESTION, NOT A CONTACT FIELD.
        # Fielmann's consent dropdown is headed by a paragraph that ends "by
        # post or email"; the hint carried that word, the control was renamed
        # "Email", and the profile address was offered to three consent
        # options until the run stopped. A list cannot hold a name, an address
        # or a number the applicant types.
        if (
            kind in {"select", "combobox", "radio", "checkbox_group"}
            and len(raw) > 60
            and hinted in {
                "First Name", "Last Name", "Full Name", "Email", "Phone Number",
                "LinkedIn URL", "Website / Portfolio", "Postal Code", "Address",
            }
        ):
            hinted = ""
        # A paragraph that mentions a place is not that place either: "For
        # compliance with Federal and State ... Laws ... inform us if you are a
        # physician" (Yes / No) became Province / State (BD, 2026-12-26).
        if kind in {"select", "combobox", "radio", "checkbox_group"} and len(raw) > 100 \
                and hinted in {"Province / State", "City", "Country", "Country of Residence"}:
            hinted = ""
        # ...and a location word only from the HINT is not the question's own:
        # Kapsch's Workday "Please select the answer that best describes your
        # veteran status" carried "federal and state laws" in its hint and
        # became "Province / State" = Istanbul (2026-10-19).
        # Text too: Hyve's Workday "...compensation expectation ... in the
        # currency of the country you are applying to" became "Country" and
        # got "Turkey" typed into the salary box.
        # A STATUS IS NOT A PLACE: Amazon's "Immigration status in selected
        # country/region:" became Province / State and was answered Istanbul.
        # Acronis' Workday "Work Eligibility" button echoes its value ("I'm not
        # authorized to work in this country right now") as its hint and was
        # renamed Country, then answered "I'm a citizen" (2026-11-12).
        if hinted and re.search(r"\b(?:status|immigration|visa|permit|authori[sz]\w*|sponsor\w*|citizenship|eligib\w*)\b", f"{raw_n} {hint_n}") \
                and hinted in {"Province / State", "City", "Country", "Country of Residence", "Address", "Postal Code"}:
            hinted = ""
        if hinted and len(raw) > 60 and (from_hint(raw) != hinted or re.search(
            r"\b(?:salary|compensation|currency|expectation|pay|wage|years|experience|describe|explain|why)\b", raw_n,
        )):
            hinted = ""

        if error_label:
            repaired_error = FieldExtractionMixin._clean_label(error_label)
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

        # A BOX THAT NAMES ANOTHER OWNER IS THAT OWNER'S. Paylocity's work
        # history reads "Company Phone Number" / "Company Website" over ids
        # workHistory.companyPhone / companyUrl; the identity rule made them
        # Phone Number and Website / Portfolio, and the applicant's own phone
        # and GitHub went into the employer's boxes.
        if hinted and FormEngineConstants._OTHER_OWNER_RX.search(
            f"{raw_n} {hint_n}",
        ) and hinted in {"Phone Number", "Email", "Website / Portfolio", "Address", "City",
                         "Province / State", "Postal Code", "Full Name", "First Name", "Last Name"}:
            # Also past the type fallbacks below (tel -> "Phone Number").
            if raw:
                return raw
            hinted = ""

        # A TEL BOX CALLED "CONTACT NUMBER" IS THE PHONE (Axiom, Simple Job
        # Board, 2026-11-29): kept as its own label, nothing in the profile
        # answered it and the required box went to the model, which refused.
        if kind == "tel" and re.fullmatch(
            r"(?:your |primary |alternate |alternative |secondary )?(?:contact|mobile|cell|whatsapp)"
            r"(?: phone)? (?:number|no)",
            normalize_text(raw).strip(),
        ):
            return "Phone Number"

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
            # The visible label naming ANOTHER identity wins: ASP.NET
            # prefixes every name with its container
            # ("...FirstNameLastNameEmailFE1$TxtLastName"), so Last name,
            # E-mail and Phone were all renamed First Name (elevato).
            visible = (
                from_hint(raw)
                if raw and not generic_raw and len(raw) <= 40
                and kind in {"text", "email", "tel", "url", ""}
                else ""
            )
            if visible and visible != hinted and (visible in strong_identity or visible == "Middle Name"):
                return visible
            # A visible label naming ANOTHER field beats a copied name=: UCB's
            # Phenom form gives "Current Job Title" name="lastName" and it was
            # answered with the surname.
            if raw and not generic_raw and not visible and re.search(
                r"\b(?:title|employer|company|position|role|school|university|reference|secondary|"
                r"local language|nationality|middle|preferred|nickname|known as)\b", raw_n,
            ):
                return raw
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
            first, *rest = re.split(r"(?<=[?:])\s+|\s{2,}", raw, maxsplit=1)
            first = first.strip(" :")
            # "...this position? Please also detail any transferable experience"
            # is one question: the second sentence changes what the answer must
            # contain, so it is not helper text. Trimmed, the textarea got "3".
            from ..ai.intent_classification import asks_for_detail
            if 2 <= len(first) <= 70 and not (rest and asks_for_detail(rest[0])):
                raw = first

        if normalize_text(raw) in {"name", "your name", "applicant name", "candidate name"}:
            # "Name" of a degree: Bizneo's ...professional_educations_attributes
            # [..][degree] under "Training" got the applicant's own name.
            if normalize_text(raw) == "name" and re.search(r"(?i)educations?_attributes.*degree", str(semantic_hint or "")):
                return "Programme"
            return "Full Name"
        if kind == "email":
            return "Email"
        if kind == "tel" and not FormEngineConstants._NUMERIC_NOT_PHONE_RX.search(f"{raw_n} {hint_n}"):
            # Its own name says it is the extension (Sanofi), not the number.
            if re.search(r"(^| )(extension|ext|durchwahl|dahili)( |$)", raw_n):
                return raw
            return "Phone Number"
        if kind == "file" and (not raw or len(raw) > 80):
            # An upload control with nothing readable of its own used to be
            # named CV / Resume unconditionally, and _file_slot then handed it
            # the CV. That is how join.com's bare dropzone on
            # /apply/coverLetter received the applicant's CV as their cover
            # letter. Ask the surrounding section first, then the step itself,
            # and only fall back to the CV when neither names another document.
            slot = FileUploadMixin._document_slot_in(context[:600]) or page_slot
            if slot == "cover":
                return "Cover Letter"
            if slot == "photo":
                return "Photo"
            return "CV / Resume"
        return raw

    @staticmethod
    def _clean_label(value: str) -> str:
        value = re.sub(r"\s+", " ", value or "").strip()
        # Fresha writes "Your Linkedln Profile URL" with a small L: no owner
        # knew it and the job stopped (2026-12-22).
        value = re.sub(r"(?i)linked[l1|]n\b", "LinkedIn", value)
        # THE OPEN CALENDAR IS NOT PART OF THE QUESTION. Workable's month picker
        # put "Start date (Optional) SVGs not supported by this browser.
        # Previous Year 2026 Jan Feb ..." into the label; read as a year box it
        # got "2025", which its MM/YYYY mask drops (2026-12-12).
        cut = re.search(r"(?i)\s*(?:svgs? (?:is |are )?not supported by this browser|"
                        r"\b(?:previous|next) (?:year|month)\b\W*\w*\W*\d{4}\b(?=\W*$|\W*(?:jan|feb|su|mo|next)\w*\b)).*$", value)
        if cut and cut.start() > 2:
            value = value[: cut.start()].strip()
        # "(not required)" is a whole marker; the rule below took only
        # "required)" and left Dstny's "Motivation (not".
        value = re.sub(
            r"\s*[(\[]\s*(?:not required|not mandatory|optional|optionnel|facultatif|"
            r"freiwillig|optioneel|opcional|opzionale)\s*[)\]]\s*$",
            "", value, flags=re.I,
        )
        value = re.sub(
            r"\s*(?:\(|\[)?(?:required|pflichtfeld|erforderlich|obligatoire|"
            r"obbligatorio|obligatorio|verplicht|obligatorisk|pakollinen|"
            r"wymagane|povinne|povinné|povinne pole|obligatoriu)(?:\)|\])?\s*$",
            "", value, flags=re.I,
        )
        value = re.sub(r"\s*\*\s*$", "", value)
        return value.strip()
