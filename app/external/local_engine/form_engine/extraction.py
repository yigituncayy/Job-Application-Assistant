"""Reading the live DOM into an ordered queue of DetectedField.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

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
)
from ..probe import deep_script
from .constants import FormEngineConstants

from .uploads import FileUploadMixin


class FieldExtractionMixin(FormEngineConstants):
    """Reading the live DOM into an ordered queue of DetectedField."""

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
        text = normalize_text(f"{field.label} {field.context_text[:500]}")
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
                      if(text.length>=40) section=text;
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
                    value:clean('value' in el ? el.value : el.innerText),
                    checked:Boolean(el.checked || el.getAttribute('aria-checked')==='true'),
                    own:ownText.slice(0,500),
                    declared:declared.slice(0,300),
                    label:labelText.slice(0,500),
                    context:context.slice(0,500),
                    section:section.slice(0,700),
                    hint:clean([ownText,labelText,context,section].filter(Boolean).join(' ')).slice(0,1400)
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
            # `own` is every identifying attribute joined together. It is
            # useful as a HINT and ruinous as a label, so it is the last
            # resort and the declared name comes first.
            label = str(
                info.get("label")
                or info.get("declared")
                or info.get("context")
                or info.get("own")
                or ""
            ).strip()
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
        value = re.sub(
            r"\s*(?:\(|\[)?(?:required|pflichtfeld|erforderlich|obligatoire|"
            r"obbligatorio|obligatorio|verplicht|obligatorisk|pakollinen|"
            r"wymagane|povinne|povinné|povinne pole|obligatoriu)(?:\)|\])?\s*$",
            "", value, flags=re.I,
        )
        value = re.sub(r"\s*\*\s*$", "", value)
        return value.strip()
