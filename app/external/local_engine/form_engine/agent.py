"""The per-field AI agent: observation, plan, policy gate.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant

from ..dom_utils import clear_of_cover
from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS
from ..ai.intent_classification import asks_for_detail, bare_no_is_asked_for
from ..ai.semantic_base import is_bare_boolean
from ..ai.skill_checklist import experience_question_yes, skill_checklist_value
from ..ai.form_agent_v2 import action_compatible
from ..ai.form_agent_v2 import classify_intent
from ..ai.form_agent_v2 import dependency_hint
from ..ai.form_agent_v2 import is_boolean_intent
from ..ai.form_agent_v2 import plan_from_profile_object
from ..ai.form_agent_v2 import semantic_compatible
from ..models import DetectedField
from ..probe.deep_dom import deep_script
from ..utils import find_option
from ..utils import normalize_text
from dataclasses import replace
from datetime import date
from typing import Any
import re
from .common import (
    COVER_LETTER_INTENTS,
    _MONTH_NAMES,
)
from .constants import FormEngineConstants
from .silent_lists import SilentLists

from .answers import AnswerSelectionMixin


#: (host, label) of country lists that never answered a typed search, this run.
_SILENT_COUNTRY_SEARCH = SilentLists("silent_country_search")


class FieldAgentMixin(FormEngineConstants):
    """The per-field AI agent: observation, plan, policy gate."""

    @staticmethod
    def _selectize_rows(target) -> list[str]:
        """Every row of the selectize widget this input belongs to, open or not."""
        try:
            rows = target.evaluate(r"""el => {
              const host = el.closest('.selectize-control');
              if (!host) return [];
              const drop = host.querySelector('.selectize-dropdown') || document.querySelector(
                '.selectize-dropdown[data-selectize-for="' + (el.id || '') + '"]');
              if (!drop) return [];
              return [...drop.querySelectorAll('[data-selectable]')].map(o => String(o.textContent || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
            }""")
        except Exception:  # noqa: BLE001
            return []
        return [str(r) for r in rows or [] if str(r).strip()]

    @staticmethod
    def _agent_option_semantic_key(field: DetectedField) -> str:
        return "semantic:" + "|".join((
            str(field.frame_url or ""),
            str(field.dom_id or field.fingerprint or field.key),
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
            and not AnswerSelectionMixin._is_stepper_pseudo_option(x)
        ]
        # Never click a radio/checkbox merely to observe it: that would mutate
        # the application before a decision. Native/custom dropdowns are safe to
        # open and close without selecting an option.
        return field.kind in {"select", "combobox"} and len(meaningful) < 2

    #: Rows of the popup the current control opened (``meta`` = its ids + box).
    _LIVE_ROWS_JS = r"""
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
                          // A combobox may own a GRID (ARIA 1.2): Oracle's
                          // Degree list is role=grid of gridcells, and read as
                          // nothing, the planner typed "Bachelor's degree" into
                          // a list without that row and blur committed
                          // "Master's Degree".
                          // The open list can live in a shadow root (SmartRecruiters
                          // spl-autocomplete): read the composed tree.
                          const containers=[...window.__EAA.deepQueryAll(
                            '[role="listbox"],[role="menu"],[role="grid"],[data-radix-popper-content-wrapper],'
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
                            const nodes=[...window.__EAA.deepQueryWithin(root, 
                              '[role="option"],[role="menuitemradio"],[role="menuitem"],[role="gridcell"],'
                              +'[data-value],li,[class*="option" i],' + '[id*="-select-row-" i],[class*="ListItem"]'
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
    """

    def _discover_live_options(
        self, field: DetectedField, *, leave_open: bool = False,
    ) -> list[str]:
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
        # AN EMPTY SEARCH BOX ANSWERS ONCE. Greenhouse's City opens an empty
        # listbox until something is typed; every caller (prepare, its 0.9 s
        # retry, the writer) opened and closed it again -- four opens, ~3 s,
        # before the one that typed.
        search_boxes = self._agent_search_box_keys
        if cache_key in search_boxes or semantic_key in search_boxes:
            return list(field.options or [])

        target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
        if not target.count():
            return list(field.options or [])
        # A UI5 select lists its rows through its control; opening its popover
        # inside a UI5 dialog and pressing Escape closed the dialog (Schwarz
        # Digits). Read, never open.
        try:
            ui5 = target.evaluate(self._UI5_SELECT_JS, None)
        except Exception:  # noqa: BLE001
            ui5 = None
        if ui5 and ui5.get("texts"):
            rows = [t for t in ui5["texts"] if str(t).strip()]
            self._agent_live_option_cache[cache_key] = rows
            return rows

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
        elif self._selectize_rows(target):
            # selectize keeps every row in its (hidden) dropdown; typing
            # into it as a "search box" found nothing (Cartrack/traffit).
            options = self._selectize_rows(target)
        else:
            try:
                target_meta = dict(target.evaluate(
                    r"""
                    el => {
                      const r=el.getBoundingClientRect();
                      const ids=(()=>{let own=[el.getAttribute('aria-controls'),el.getAttribute('aria-owns')];if(!own.some(Boolean)){for(let a=el.parentElement,d=0;a&&d<5;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==el&&x.type!=='hidden'))break;if(a.getAttribute('aria-haspopup')==='listbox'&&(a.getAttribute('aria-owns')||a.getAttribute('aria-controls'))){own=[a.getAttribute('aria-controls'),a.getAttribute('aria-owns')];break;}}}return own;})()
                        .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean);
                      return {ids,expanded:el.getAttribute('aria-expanded'),x:r.x,y:r.y,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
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
            # ANOTHER QUESTION'S OPEN LIST COVERS THIS ONE. A forced click on
            # Red Bull's "How did you hear about this job?" landed on the
            # commute question's list still open above it, and its Yes/No
            # became this question's options.
            if target_meta.get("expanded") != "true":
                self._safe_escape()
            # THE LIST THIS CLICK OPENS IS THE ONE THAT WAS NOT THERE BEFORE.
            # Workday's 2SLGBTQIA+ button names no list (no aria-controls);
            # the ethnicity checklist open beside it gave its rows instead.
            try:
                self.page.evaluate("""() => { for (const l of document.querySelectorAll('[role="listbox"]')) {
                  const r = l.getBoundingClientRect(); if (r.height > 0) l.setAttribute('data-eaa-preopen', '1');
                  else l.removeAttribute('data-eaa-preopen'); } }""")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_discover_live_options.preopen")
            try:
                if target_meta.get("expanded") != "true":
                    clear_of_cover(target)
                    target.click(force=True, timeout=1000)
                opened = True
            except Exception:
                try:
                    target.press("Space", timeout=650)
                    opened = True
                except Exception:
                    opened = False
            if opened:
                keep_open = False
                try:
                    self.page.wait_for_timeout(80)
                    # Ownership often appears only AFTER opening (Workday).
                    # Read the current popup, not a neighbour's nearby list.
                    popup_meta = target.evaluate(r"""el => {
                      const ids=(()=>{let own=[el.getAttribute('aria-controls'),el.getAttribute('aria-owns')];if(!own.some(Boolean)){for(let a=el.parentElement,d=0;a&&d<5;d+=1,a=a.parentElement){if([...a.querySelectorAll('input,select,textarea')].some(x=>x!==el&&x.type!=='hidden'))break;if(a.getAttribute('aria-haspopup')==='listbox'&&(a.getAttribute('aria-owns')||a.getAttribute('aria-controls'))){own=[a.getAttribute('aria-controls'),a.getAttribute('aria-owns')];break;}}}return own;})()
                        .filter(Boolean).flatMap(v=>v.split(/\s+/)).filter(Boolean);
                      const root=ids.length===1 ? el.getRootNode().getElementById?.(ids[0]) : null;
                      return {ids, fixed:el.tagName==='BUTTON' && el.getAttribute('aria-haspopup')==='listbox'
                        && !!root && !root.querySelector('input:not([type="hidden"]):not([readonly]),[contenteditable="true"]')};
                    }""")
                    target_meta["ids"] = popup_meta.get("ids", [])
                    keep_open = bool(popup_meta.get("fixed"))
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_discover_live_options")
                # A list fetched on open (SuccessFactors) is drawn after 80ms.
                self._await_owned_popup_rows(target)
                awaiting_input = getattr(self, "_last_popup_state", "") == "awaiting-input"
                def read_rows() -> list[str]:
                    # The popup this control OWNS first (dropdowns.py): it
                    # resolves the list in the control's own root. The
                    # page-level read below matched ids document-wide, and
                    # Red Bull names every list "listbox" -- "How did you
                    # hear about this job?" got the previous Yes/No.
                    if not target_meta.get("ids"):
                        try:
                            fresh = self.page.evaluate("""() => {
                              const lists = [...document.querySelectorAll('[role="listbox"]:not([data-eaa-preopen])')]
                                .filter(l => l.getBoundingClientRect().height > 0
                                  && l.getAttribute('data-automation-id') !== 'selectedItemList');
                              if (lists.length !== 1) return null;
                              return [...lists[0].querySelectorAll('[role="option"]')]
                                .map(o => (o.innerText || '').replace(/\\s+/g, ' ').trim()).filter(Boolean);
                            }""")
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "_discover_live_options.fresh")
                            fresh = None
                        if fresh:
                            return [str(x) for x in fresh]
                    try:
                        raw_owned = self._own_popup_option_texts(target)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_discover_live_options.own_popup")
                        raw_owned = None
                    owned = [str(x).strip() for x in (raw_owned or []) if str(x).strip()]
                    if owned:
                        return owned
                    # ITS OWN LIST IS EMPTY: that is the answer (a search box
                    # awaiting input). The page-wide read took Google Careers'
                    # chip row ("Remove" tooltips, an added location) as the
                    # rows of an empty search list and answered "Remove".
                    if raw_owned is not None:
                        return []
                    try:
                        rows = self._scope.evaluate(
                            deep_script(self._LIVE_ROWS_JS), target_meta,
                        ) or []
                    except Exception:
                        rows = []
                    return [str(x).strip() for x in rows if str(x).strip()]

                options = read_rows()
                # A ROW'S STATE IS NOT ITS TEXT: Workday checklists append
                # "checked" / "not checked" to every row (BCI ethnicity).
                options = [re.sub(r"(?i)\s+(?:not\s+)?(?:checked|selected)\s*$", "", o).strip() or o for o in options]
                # AN OPEN LIST SAYS WHETHER IT TAKES SEVERAL. Nebius (Gravity
                # UI g-select) marks nothing on the closed control; its rows
                # carry a tick icon only in multiple mode. Read as single,
                # "Which languages do you speak?" got Turkish alone (2026-10-28).
                try:
                    if options and target.evaluate(r"""el => {
                      const ids=[el.getAttribute('aria-controls'),el.getAttribute('aria-owns'),
                        el.id ? 'select-popup-'+el.id : ''].filter(Boolean).flatMap(v=>v.split(/\s+/));
                      const roots=ids.map(i=>document.getElementById(i)).filter(Boolean);
                      return roots.some(r=>r.getAttribute('aria-multiselectable')==='true'
                        || !!r.querySelector('[aria-multiselectable="true"],.g-select-list__tick-icon'));
                    }"""):
                        self._agent_multi_fingerprints.add(str(field.fingerprint or ""))
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_discover_live_options.multi")
                # A list still sliding in (or one appearing as an overlay
                # closes) paints its rows one by one: Revolut's two start
                # periods and seven faculties were read as their last row
                # alone. A short list is read again until it stops growing.
                for _ in range(3):
                    if not options or len(options) >= 12:
                        break
                    self.page.wait_for_timeout(110)
                    again = read_rows()
                    if len(again) <= len(options):
                        break
                    options = again
                # ADP'S LIST ARRIVES A SECOND LATE, inside its own shadow root.
                # "Candidate Source" read as empty, "LinkedIn" was typed at it
                # three times and the page agent took over: 90 s (Aptiv,
                # 2026-12-27). Only the source question waits here; ADP pages
                # its long lists, and half a country list is worse than none.
                if not options and re.search(r"(?i)\bsource\b|\bjob boards?\b|\bhear(?:d)? (?:about|of)\b", str(field.label or "")):
                    options = self._late_shadow_rows(target)
                # THE ARROW, WHEN THE BOX DOES NOT OPEN. SuccessFactors' UI5
                # value-help input opens its list only from the arrow button
                # beside it; clicking the box read nothing, the policy wrote
                # "Male" into a list of F / M / O, and Gender and Title went
                # to a human on every run.
                if not options and not awaiting_input and self._open_own_dropdown_toggle(target):
                    # Its rows are fetched after the click. Closed before they
                    # arrived, the list opened anyway and the NEXT field read
                    # it: Title's Mr/Mrs/Mx became Country of birth's options.
                    import time as _time
                    deadline = _time.monotonic() + 2.5
                    while not options and _time.monotonic() < deadline:
                        self.page.wait_for_timeout(150)
                        options = read_rows()
                # THE LIST THAT WAS READ IS THE LIST THAT IS ANSWERED.
                #
                # Closing it here meant every choice question was opened to
                # read, closed, and opened again to click -- the applicant
                # watched each Yes/No flicker before it was marked. A single
                # choice about to be decided stays open; the writer clicks its
                # row without reopening (`_select_virtualized_dropdown`) and
                # anything else closes it first (`_close_discovered_list`).
                # Only a control that SAYS it is open is left open: that is
                # the same signal the writer reads to skip its click.
                if (
                    not keep_open and leave_open and options
                    and self._popup_expanded_state(target) == "true"
                ):
                    keep_open = True
                    self._discovery_open_key = str(field.key or "")
                # A LIST LEFT OPEN IS ALWAYS REMEMBERED. Workday's veteran list
                # was read, the optional question skipped, and nobody knew it
                # was open: the next click ("I agree") landed on its row "I
                # identify as ... protected veterans" and went out (2026-12-25).
                elif keep_open:
                    self._discovery_open_key = str(field.key or "")
                try:
                    if not keep_open:
                        self._safe_escape()
                except Exception as _obs_exc:
                    obs.swallowed(_obs_exc, "_discover_live_options")
                if not options and awaiting_input:
                    search_boxes.update({cache_key, semantic_key})

        # A PICKED PILL IS STILL A ROW. Tally hides chosen rows from its list:
        # with nine pills on a "Choose 3" box the list offered two, and the
        # answer was chosen from those two leftovers.
        picked: list[str] = []
        if getattr(field, "multiple", False) and hasattr(self, "_multi_select_chips"):
            try:
                picked = [c for c in (self._multi_select_chips(target) or []) if str(c).strip()]
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_discover_live_options.picked")
        # Merge extractor options first, then live observations, keeping order.
        merged: list[str] = []
        seen: set[str] = set()
        for item in [*list(field.options or []), *options, *picked]:
            raw = str(item or "").strip()
            key = normalize_text(raw)
            # A WIDGET'S PLACEHOLDER ROW IS NOT AN ANSWER. InRecruiting's
            # province list opens on "Seleziona"; offered as a candidate, it
            # was matched, written, and confirmed -- the AI even returned it
            # with conf=0.99 -- leaving an obliged field visibly unanswered
            # while the log said the question was done.
            if raw and key and key not in seen and not self._is_stepper_pseudo_option(raw)                     and not self._PLACEHOLDER_RX.match(raw):
                seen.add(key)
                merged.append(raw)
        # ONE ROW SAYING "Not found" IS AN EMPTY LIST, not a choice (2026-12-27).
        if len(merged) == 1 and len(merged[0]) <= 60 and self._DROPDOWN_EMPTY_ROW_RX.search(merged[0]):
            merged = []
        if merged and tag != "select":
            merged = self._reveal_applicant_country_rows(field, target, merged)
            merged = self._reveal_salutation_row(field, target, merged)
            merged = self._reveal_own_city_row(field, merged)
        if merged:
            self._agent_live_option_cache[cache_key] = merged
            self._agent_live_option_cache[semantic_key] = merged
            if len(merged) != len(list(field.options or [])):
                print(f"      [FORM-AGENT] live options discovered: {field.label[:80]} -> {len(merged)}")
        return merged

    def _reveal_salutation_row(self, field: DetectedField, target: Any, merged: list[str]) -> list[str]:
        """EY's title list opens on 96 rows (Abbot ... Lady) and "Mr" is past them.

        Seven models answered "Mr" and were refused as "not on the list"
        (45 s). The list is asked for it, as the country lists are.
        """
        if field.kind != "combobox" or len(merged) < 50:
            return merged
        mister = re.compile(r"(?i)^\s*mr\.?\s*$")
        if any(mister.match(str(row)) for row in merged) or classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(merged),
        ) != "SALUTATION":
            return merged
        found: list[str] = []
        try:
            if self._type_search_term(target, field, "Mr"):
                rows = self._wait_for_real_dropdown_options(1800, target)
                found = [row for row in rows if mister.match(str(row))]
            self._clear_text_control(field)
            self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reveal_salutation_row")
        return [*merged, *found[:1]]

    def _reveal_own_city_row(self, field: DetectedField, merged: list[str]) -> list[str]:
        """Meta's "Current location" opens on its 159 offices; the applicant's
        city is one search away. No office was true, every model gave up and
        Submit was refused over an empty box (2026-12-25)."""
        from ..utils import canonical_country_option

        if field.kind != "combobox" or len(merged) < 50 or getattr(field, "multiple", False):
            return merged
        cities = [normalize_text(c) for c in applicant.city_spellings() if c]
        if any(c in normalize_text(str(row)) for c in cities for row in merged) or classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(merged),
        ) not in {"CURRENT_LOCATION", "CURRENT_CITY", "PROFILE_CITY"}:
            return merged
        rows = [str(r) for r in self._typed_rows(field, applicant.city())]
        # "Istanbul, Istanbul Province, Turkey", not "Tuzla, Istanbul".
        own = [r for r in rows if any(normalize_text(r).startswith(c) for c in cities)]
        found = [r for r in own if canonical_country_option(r.split(",")[-1])] or own
        if found:
            print(f"      [FORM-AGENT] {field.label[:60]}: uzun listede arandı; listedeki adı: {found[0]!r}")
        return [*merged, *found[:1]]

    @property
    def _COUNTRY_SEARCH_STEMS(self) -> tuple[str, ...]:
        """Distinct three-letter heads of the applicant country's names in the
        languages these lists use: "Tur" finds Turkey/Turquía/Turquie/Turchia,
        "Tür" finds Türkiye/Türkei. A filter matches the letters as typed."""
        heads = [s for item in (applicant.home(), applicant.citizenship()) for s in applicant.country_search_stems(item)]
        return tuple(dict.fromkeys(heads))

    def _reveal_applicant_country_rows(
        self, field: DetectedField, target: Any, merged: list[str],
    ) -> list[str]:
        """A long type-to-filter country list shows a page, not the list.

        SuccessFactors' picklist opens on its first 100 rows (Afghanistan to
        Guatemala) and filters on keystrokes. Read as "all the options", the
        Country list had no Türkiye, so the policy chose the visible regional
        fallback "Asia/Pacific Other"; Nationality, whose list says "Turkey",
        was searched as "Türkiye" and given up. The rows that answer are one
        search away: ask the list itself, then decide.
        """
        from ..utils import canonical_country_option, is_home_demonym

        if field.kind != "combobox":
            return merged
        # A SHORT LIST OF COUNTRIES IS A FIRST PAGE TOO. Kinguin's Traffit
        # select2 opens on six neighbours (Polska, Ukraine, Hungary...) and
        # loads the rest by search; the six were taken as the whole list and
        # Country stopped the application for a human.
        from app.country_pay import country_of

        # Revolut's virtual list paints Afghanistan..Antigua: nine rows the
        # European pay table does not name. An alphabetical country page is
        # recognised by its own first rows too.
        world = {
            "afghanistan", "aland islands", "albania", "algeria", "american samoa", "andorra",
            "angola", "anguilla", "antarctica", "antigua and barbuda", "argentina", "armenia",
            "aruba", "australia", "austria", "azerbaijan", "bahamas", "bahrain", "bangladesh",
            "barbados", "belarus", "belgium", "belize", "benin", "bermuda", "bhutan", "bolivia",
            "brazil", "canada", "chile", "china", "colombia", "egypt", "india", "japan", "mexico",
        }
        countries = sum(
            1 for item in merged
            if canonical_country_option(item) or country_of(str(item)) or normalize_text(str(item)) in world
        )
        if len(merged) < 50 and not (countries >= 4 and countries >= 0.8 * len(merged)):
            return merged

        if any(canonical_country_option(item) for item in merged):
            return merged
        if canonical_country_option(str(field.value or "")):
            return merged
        intent = classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(merged),
        )
        if intent not in {"RESIDENCE_COUNTRY", "CITIZENSHIP_COUNTRY", "NATIONALITY"}:
            return merged
        try:
            typeable = bool(target.evaluate(
                "el => el.tagName === 'INPUT' && !el.readOnly && !el.disabled"
                " && !['button','submit','checkbox','radio'].includes(String(el.type||'').toLowerCase())"
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reveal_applicant_country_rows.typeable")
            typeable = False
        if not typeable:
            # A BUTTON-SHAPED PICKER SEARCHES IN ITS OWN POPUP. Revolut's
            # "Current country" is <input type=button value="United Kingdom">
            # whose list opens with a focused search box; nothing could be
            # typed into the button, nine rows were the whole list and the
            # field stayed on United Kingdom.
            return self._reveal_country_via_popup_search(field, target, merged)
        def applicant_row(row: str) -> str:
            # The filter bolds what was typed: <b>Tur</b>key reads "Tur key".
            if canonical_country_option(row):
                return row
            joined = row.replace(" ", "")
            if canonical_country_option(joined):
                return joined
            # A nationality list names people: "Turkish" was found by the
            # search and thrown away, "Asia/Pacific Other" sent (H-FARM).
            return joined if intent != "RESIDENCE_COUNTRY" and is_home_demonym(joined) else ""

        # A LIST THAT IGNORES TYPING IGNORES EVERY STEM. Paylocity's Country
        # kept its first page through three searches: 35 s each time, twice a
        # form, and the writer then found "Turkey" in 2 s (2026-12-25).
        import time as _time
        from urllib.parse import urlsplit

        silent_key = (urlsplit(str(self.page.url or "")).netloc, normalize_text(str(field.label or "")))
        if silent_key in _SILENT_COUNTRY_SEARCH:
            return merged
        found: list[str] = []
        reacted = False
        for stem in self._COUNTRY_SEARCH_STEMS:
            self._check_cancelled()
            if not self._type_search_term(target, field, stem):
                break
            stem_deadline = _time.monotonic() + 7.0
            # The filter answers from the server: read at once, the rows are
            # still the first page ("Afghan ... "), and all three searches were
            # over in 3 s without seeing Türkiye (H-FARM, 2026-12-12).
            before = [str(row) for row in merged[:8]]
            for _ in range(7):
                rows = self._wait_for_real_dropdown_options(1800, target)
                found = [name for name in (applicant_row(row) for row in rows) if name]
                changed = bool(rows) and [str(row) for row in rows[:8]] != before
                reacted = reacted or changed or bool(getattr(self, "_list_said_empty", False))
                if found or (changed and len(rows) < 60) or (not reacted and _time.monotonic() >= stem_deadline):
                    break
                self.page.wait_for_timeout(350)
            if found:
                break
            if not reacted:
                _SILENT_COUNTRY_SEARCH.add(silent_key)
                obs.event("options.country_search_silent", host=silent_key[0], label=silent_key[1][:80])
                break
        try:
            self._clear_text_control(field)
            self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reveal_applicant_country_rows.reset")
        if not found:
            return merged
        print(
            f"      [FORM-AGENT] {field.label[:60]}: uzun listede arandı; "
            f"listedeki adı: {found[0]!r}"
        )
        obs.event("options.country_revealed", label=str(field.label or "")[:120], row=found[0][:80])
        return [*merged, *[row for row in found if row not in merged]]

    def _reveal_country_via_popup_search(
        self, field: DetectedField, target: Any, merged: list[str],
    ) -> list[str]:
        from ..utils import canonical_country_option

        found: list[str] = []
        for stem in self._COUNTRY_SEARCH_STEMS:
            self._check_cancelled()
            try:
                if str(target.get_attribute("aria-expanded") or "") != "true":
                    target.click(timeout=2_000)
                    self.page.wait_for_timeout(350)
                focused = bool(self.page.evaluate(
                    "() => { const a = document.activeElement; return !!a && a.tagName === 'INPUT'"
                    " && !['button','submit','checkbox','radio'].includes(String(a.type||'').toLowerCase()); }"
                ))
                if not focused:
                    break
                self.page.keyboard.press("Control+A")
                self.page.keyboard.press("Backspace")
                self.page.keyboard.type(stem, delay=40)
                # The search box owns the list it filters (aria-controls).
                search_box = self.page.locator(":focus").first
                self.page.wait_for_timeout(500)
                rows = self._wait_for_real_dropdown_options(1800, search_box)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_reveal_country_via_popup_search")
                break
            found = [
                row for row in rows
                if canonical_country_option(row)
                or canonical_country_option(row.replace(" ", ""))
            ]
            if found:
                break
        try:
            self.page.keyboard.press("Control+A")
            self.page.keyboard.press("Backspace")
            self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_reveal_country_via_popup_search.reset")
        if not found:
            return merged
        print(f"      [FORM-AGENT] {field.label[:60]}: liste kendi aramasında bulundu: {found[0]!r}")
        return [*merged, *[row for row in found if row not in merged]]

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

    _SIGNED_TODAY_RX = re.compile(
        r"(?i)\btoday['\u2019`]?s? date\b|\bcurrent date\b|\bdate of (?:signature|signing)\b"
        r"|\bsignature date\b|\bdate signed\b|\bdate of (?:this )?application\b")

    #: What stands written over a group of two or three date-part controls.
    _DATE_PARTS_HEADING_JS = r"""el => {
      const controls = 'select,input:not([type=hidden]),textarea,[role=combobox]';
      for (let box = el.parentElement, up = 0; box && up < 9; up++, box = box.parentElement) {
        const held = box.querySelectorAll(controls).length;
        if (held > 6) return '';
        if (held < 2) continue;
        const copy = box.cloneNode(true);
        copy.querySelectorAll('select,option,script,style,[role=combobox],[role=listbox]').forEach(n => n.remove());
        const said = (copy.textContent || '').replace(/[\u200b\ufeff]/g, '').replace(/\s+/g, ' ').trim();
        if (/[a-z]/i.test(said.replace(/year|month|day/gi, ''))) return said.slice(0, 200);
      }
      return '';
    }"""

    def _late_shadow_rows(self, target) -> list[str]:
        """The rows of a shadow-root select (sdf-select-simple), waited for."""
        import time as _time

        try:
            if not target.evaluate("el => el.hasAttribute('data-eaa-shadow-select')"):
                return []
            if self._popup_expanded_state(target) != "true":
                target.click(timeout=1_500)
            deadline, seen = _time.monotonic() + 3.0, []
            while _time.monotonic() < deadline:
                self.page.wait_for_timeout(200)
                rows = target.evaluate(r"""el => [...el.getRootNode().querySelectorAll('[role="option"]')]
                  .filter(o => o.getBoundingClientRect().height > 0)
                  .map(o => (o.innerText || '').replace(/\s+/g, ' ').trim()).filter(t => /[\p{L}\p{N}]/u.test(t))""") or []
                if rows and rows == seen:
                    return [str(r) for r in rows]
                seen = rows
        except Exception as exc:  # noqa: BLE001
            obs.swallowed(exc, "_discover_live_options.late_shadow_rows")
        return []

    def _start_date_part_plan(self, field: DetectedField, options: list[str]) -> dict[str, Any] | None:
        """Day / Month / Year boxes under "when would you be available to start?".

        PageUp names each box "<question> Day" through aria-labelledby; read as
        a bare "Day" the model guessed 1 June, and the year box cut
        "Immediately" to "Imme" (2026-12-25). Each part takes its own piece of
        the applicant's start date.
        """
        from ..ai.option_matching import _availability_date
        from .answer_selection import _date_for_part, _date_part_of_field

        if str(field.kind or "") not in {"select", "combobox", "text"} or not _date_part_of_field(field):
            return None
        question = str(field.label or "")
        try:
            question += " " + str(self.field_locator(field.key).evaluate(
                "el => (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean)"
                ".map(id => (el.getRootNode().getElementById?.(id) || {}).innerText || '').join(' ')"
            ) or "")
        except Exception as exc:  # noqa: BLE001 - the label alone still decides
            obs.swallowed(exc, "start_date_part.question")
        # THE PARTS NAME ONLY THEMSELVES. Talemetry writes "Today's Date *" over
        # three lists called Year / Month / Day: the model signed 1 June 2025
        # (Ohio Cat, 2026-12-27). The heading of the smallest box holding just
        # these parts is their question.
        if re.fullmatch(r"(?i)\W*(?:month|day|year)\W*", str(field.label or "")):
            try:
                question += " " + str(self.field_locator(field.key).evaluate(self._DATE_PARTS_HEADING_JS) or "")
            except Exception as exc:  # noqa: BLE001
                obs.swallowed(exc, "start_date_part.heading")
        if self._SIGNED_TODAY_RX.search(question):
            return {
                "status": "planned", "intent": "SIGNATURE_DATE",
                "action": "select_option" if options else "fill_text",
                "value": _date_for_part(replace(field, options=list(options or [])), date.today().isoformat()),
                "confidence": 0.99, "grounding_keys": [],
                "short_reason": "one part of today's date",
            }
        if not re.search(r"(?i)\bavailable to (?:start|begin|commence)\b|\b(?:can|could|would) you (?:be able to )?(?:start|begin)\b"
                         r"|\b(?:available|desired|earliest|preferred|possible) start date\b|\bdate available\b"
                         # Oracle: "Earliest Available Date Day" took the first row, 1 (2026-12-27).
                         r"|\b(?:earliest |first |next )?available date\b|\bavailability date\b|\bearliest (?:possible )?(?:start|joining) date\b", question):
            return None
        profile = dict(self.profile_data or {})
        day = _availability_date(dict(profile.get("facts") or {}), dict(profile.get("personal") or {})) or date.today().isoformat()
        value = _date_for_part(replace(field, options=list(options or [])), day)
        return {
            "status": "planned", "intent": "START_AVAILABILITY",
            "action": "select_option" if options else "fill_text", "value": value,
            "confidence": 0.98, "grounding_keys": ["start_availability"],
            "short_reason": "one part of the start date",
        }

    def _dial_option_plan(self, intent: str, options: list[str]) -> dict[str, Any] | None:
        """Answer a dial-code picker with the applicant's own calling code."""
        try:
            from ..utils import dial_code_of, looks_like_dial_option_list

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
        """Rebind/promote the control and read its live options -- once per DOM.

        One field used to pay for this three or four times in a row (the
        ordered pass, the policy plan, the profile lock, the AI): each call
        opened the list again. Ryanair's eight screening questions spent 22 s
        here. Same key, same fingerprint, same DOM signature -> same answer.
        """
        memo_key = (
            str(field.key or ""), str(field.fingerprint or ""),
            getattr(self, "_last_dom_signature", None),
        )
        memo = getattr(self, "_prepare_field_memo", None)
        if memo_key[2] is not None and memo and memo[0] == memo_key:
            return memo[1]
        prepared = self._agent_prepare_field_uncached(field)
        self._prepare_field_memo = (memo_key, prepared)
        return prepared

    def _known_search_box(self, field: DetectedField) -> bool:
        """Did this control open on an empty list that waits for typing?"""
        boxes = getattr(self, "_agent_search_box_keys", set())
        return (
            f"{field.fingerprint}:{normalize_text(field.value)}" in boxes
            or self._agent_option_semantic_key(field) in boxes
        )

    def _discovered_list_reusable(self, field: DetectedField) -> bool:
        """May the list opened to read this field stay open for its write?

        Only a single-choice picker: a multi-select clicks to add each chip,
        and the dial picker has its own opening ladder.
        """
        if field.kind != "combobox" or getattr(field, "multiple", False):
            return False
        try:
            return not self._is_phone_dial_field_runtime(field)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_discovered_list_reusable")
            return False

    def _close_discovered_list(self, keep_key: str = "") -> None:
        """Close a list the option read left open, unless it is ``keep_key``'s."""
        key = getattr(self, "_discovery_open_key", "")
        if not key or (keep_key and key == keep_key):
            return
        self._discovery_open_key = ""
        try:
            target = self._scope.locator(f'[data-eaa-field="{key}"]').first
            if target.count() and self._popup_expanded_state(target) == "true":
                self._safe_escape()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_close_discovered_list")

    def _agent_prepare_field_uncached(self, field: DetectedField) -> DetectedField:
        self._close_discovered_list(keep_key=str(field.key or ""))
        # Oracle/Hermes and several legacy ATSs put our extraction marker on a
        # visual wrapper while the actual native <select> lives just inside it.
        # Rebind ownership before option discovery; otherwise the planner sees
        # options=[] and an LLM is forced to guess a country/instruction.
        prepared = field
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            shape = target.evaluate_all(
                r"""
                nodes => {
                  const node=nodes[0];
                  if(!node) return {};
                  // A date picker's dialog is not a list (Amazon "YYYY-MM").
                  const datePicker=node.getAttribute('aria-haspopup')==='dialog'
                    && /date|calendar|yyyy|mm/i.test(`${node.getAttribute('placeholder')||''} ${node.getAttribute('data-provide')||''} ${node.parentElement?.className||''}`);
                  const shape={
                    combo: !datePicker && (node.getAttribute('role')==='combobox'
                      || ['listbox','menu'].includes(node.getAttribute('aria-haspopup'))
                      || !!node.getAttribute('aria-controls')
                      || ['true','false'].includes(node.getAttribute('aria-expanded'))),
                    native: false
                  };
                  if(node.matches('input,textarea,select')) return shape;
                  const visible=el=>{
                    const r=el.getBoundingClientRect(),s=getComputedStyle(el);
                    return r.width>2&&r.height>2&&s.display!=='none'&&s.visibility!=='hidden';
                  };
                  const key=node.getAttribute('data-eaa-field');
                  if(!key) return shape;
                  // A TICK LIST IS NOT A SELECT'S WRAPPER. Qualtrics' "gender
                  // identity (mark all that apply)" checkboxes were rebound to
                  // the transgender <select> below them and the run looped.
                  if(node.querySelector('input[type="checkbox"],input[type="radio"],[role="checkbox"],[role="radio"]')) return shape;
                  let candidates=[...node.querySelectorAll('select')].filter(visible);
                  if(candidates.length!==1){
                    const root=node.closest(
                      'label,fieldset,[role="group"],[class*="question" i],'
                      +'[class*="field" i],[class*="form-group" i],div'
                    );
                    candidates=[...(root?.querySelectorAll('select')||[])].filter(visible);
                  }
                  if(candidates.length!==1) return shape;
                  node.removeAttribute('data-eaa-field');
                  candidates[0].setAttribute('data-eaa-field',key);
                  shape.native=true;
                  return shape;
                }
                """
            )
            if shape.get("native"):
                prepared = replace(field, kind="select")
                print(f"      [FORM-AGENT] structural rebind: wrapper -> native select ({field.label[:80]})")
            elif field.kind == "text" and shape.get("combo"):
                prepared = replace(field, kind="combobox")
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
        # Real rows ("35–48 hours") are choices, not a counter's +/- pair:
        # TalentGlade's radio was "promoted" to a number, answered 40, and the
        # gate never matched the receipt to the ticked row (2026-12-22).
        real_rows = [o for o in list(prepared.options or [])
                     if str(o or "").strip() and not self._is_stepper_pseudo_option(o)]
        if intent in {"START_DELAY_DAYS", "WEEKLY_AVAILABILITY_HOURS"} and not (
                prepared.kind in {"radio", "checkbox_group", "select"} and len(real_rows) >= 2):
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
        leave_open = self._discovered_list_reusable(prepared)
        try:
            options = self._discover_live_options(prepared, leave_open=leave_open)
            if not options and prepared.kind == "combobox" and not self._known_search_box(prepared) \
                    and not self._suggestions_known_silent(prepared):
                # A LIST THAT HAS JUST APPEARED OPENS EMPTY. Skeeled mounts
                # its licence-class list when "Yes" is clicked; read at once
                # it gave no rows, and "Yes" -- the only answer a list-less
                # control could get -- was typed into it three times. The
                # same read ~1 s later returned all 16 classes.
                self.page.wait_for_timeout(900)
                options = self._discover_live_options(prepared, leave_open=leave_open)
        except Exception:
            options = list(prepared.options or [])
        if not getattr(prepared, "multiple", False) and str(prepared.fingerprint or "") in getattr(self, "_agent_multi_fingerprints", set()):
            prepared = replace(prepared, multiple=True)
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
                "multiple": bool(getattr(f, "multiple", False)),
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
        # A control with its own Yes/No rows asks the question; it is not the
        # "if yes, explain" box under one. "If you are a former MAGNA employee,
        # please select Yes and enter..." opens with a condition and is still
        # the parent.
        if current.kind in {"radio", "select", "combobox"} and current.options:
            from ..utils import bool_value

            if sum(1 for option in current.options if bool_value(str(option)) is not None) >= 2:
                return "active", None
        # "If you do not currently live within commuting distance ..., are you
        # willing to relocate?" states its condition about the reader and then
        # asks; only "if yes / if so" hangs on the answer above (IDT, 2026-12-26).
        # Whatever the control's kind: Dayforce draws it as a list our reader
        # does not call a select, and the required question was skipped.
        if re.match(
                r"(?i)\W*if you\b(?! (?:answered|selected|chose|checked|said|responded|marked|ticked|replied|indicated))"
                r"[^?]{5,200},\s*(?:are|do|would|will|can|could|have) you\b[^?]*\?", own):
            return "active", None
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
        if dep.get("condition") == "NAMED_SELECTED":
            # The list that offers the named row; active only while that row
            # is chosen (Rippling: "If "Czech" is selected ..." under English).
            wanted = normalize_text(str(dep.get("option") or ""))
            for item in reversed(fields[:idx]):
                if item.kind not in {"select", "combobox", "radio", "checkbox", "checkbox_group", "multiselect"}:
                    continue
                cached = []
                try:
                    cached = list(getattr(self, "_agent_live_option_cache", {}).get(
                        self._agent_option_semantic_key(item)) or [])
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_agent_dependency_state.cache")
                listed = [normalize_text(str(o)) for o in (item.options or cached or [])]
                if wanted and (wanted in listed or any(o.startswith(wanted) for o in listed)
                               or wanted in normalize_text(str(item.value or ""))):
                    parent = item
                    break
            if parent is None:
                return "unknown", None
            chosen = [normalize_text(x) for x in re.split(r"\|\||,", str(parent.value or "")) if x.strip()]
            if not chosen:
                return "unknown", parent
            return ("active" if any(c == wanted or c.startswith(wanted) for c in chosen) else "inactive"), parent
        # THE PARENT THE CHILD NAMES. SuccessFactors draws "* School/Institution
        # Name" only after the education Country is chosen, so the nearest
        # list above "If other, enter School/Institution Name:" was Province /
        # State = Istanbul; the box was skipped and the school left "Other".
        structured = {"select", "combobox", "radio", "checkbox", "checkbox_group"}
        child = normalize_text(own)
        named = [
            item for item in fields
            if item.fingerprint != current.fingerprint and item.kind in structured
            and len(normalize_text(str(item.label or "")).strip(" *")) >= 4
            and normalize_text(str(item.label or "")).strip(" *") in child
        ]
        # Only a list ABOVE the child: Camunda's "... work and live in that
        # Country" bound itself to the address "Country" further down, never
        # answered, and the required status list stopped the job (2026-11-14).
        # A list below counts only when its name is more than one word
        # ("School/Institution Name"), not a bare "Country".
        # "* School" is the list of "enter name of College/University here"
        # (Lincoln); the box was bound to Degree and stayed empty.
        school = r"\b(?:school|college|university|institution)\b"
        if not named and re.search(school, child):
            named = [item for item in fields if item.kind in structured and item.fingerprint != current.fingerprint
                     and re.fullmatch(rf"\W*(?:name of )?{school}(?: (?:name|attended))?\W*",
                                      normalize_text(str(item.label or "")))]
        before = [item for item in named if fields.index(item) < idx]
        after = [item for item in named if fields.index(item) > idx
                 and len(normalize_text(str(item.label or "")).strip(" *").split()) >= 2]
        if before:
            parent = before[-1]
        elif after:
            parent = after[0]
        for item in ([] if parent is not None else reversed(fields[:idx])):
            if item.kind in structured:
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
        # A YES/NO CONDITION NEEDS A YES/NO PARENT. Vodafone's "please let us
        # know if you require any reasonable adjustments ... If yes please
        # confirm what these are" asks its own question; bound to "What is your
        # gender? = Male" it was skipped and the required box blocked Next.
        if condition in {"PARENT_YES", "PARENT_NO"} and not (
            raw in yes_tokens or raw in no_tokens
            or raw.split(" ")[0] in yes_tokens | no_tokens
        ):
            return "active", None
        if condition == "OTHER_SELECTED":
            active = any(re.search(rf"(?<!\w){re.escape(token)}", raw) for token in other_tokens)
        elif condition == "PARENT_YES":
            active = raw in yes_tokens or raw.startswith("yes ") or raw.startswith("ja ")
        elif condition == "PARENT_NO":
            active = raw in no_tokens or raw.startswith("no ") or raw.startswith("nein ")
        else:
            return "unknown", parent
        return ("active" if active else "inactive"), parent

    def _without_other_questions(self, field: DetectedField) -> str:
        """The text around a control, less the page's other questions.

        "What is your desired hourly wage?" and "...on-call one week per month"
        stood above "What is your desired salary?": the yearly ask was divided
        by twelve and "6250" typed (CareDx, 2026-12-26).
        """
        text = str(field.context_text or "")
        cached = getattr(self, "_extract_cache", None)
        labels = {str(f.label or "").strip() for f in (list(cached[1]) if cached else []) if f.key != field.key}
        labels.discard(str(field.label or "").strip())
        for label in sorted((one for one in labels if len(one) >= 12), key=len, reverse=True):
            text = re.sub(r"\s+".join(re.escape(word) for word in label.split()), " ", text, flags=re.I)
        return text

    def _date_beside_signature(self, field: DetectedField) -> str:
        """Today, for a bare "Date" box on the same line as a signed name, or "".

        SuccessFactors' date picker lives in a shadow root: its label is
        "Date: MM/DD/YYYY datePicker" and it carries no context, so a model
        signed Lincoln's form with the date of birth (2026-12-25).
        """
        label = str(field.label or "")
        bare = re.sub(r"(?i)\b(?:mm|dd|yyyy|yy|date ?picker)\b|[^a-z]", " ", label.casefold())
        if str(field.kind or "") not in {"text", "date"} or bare.split() not in (["date"], ["date", "signed"], ["signature", "date"]):
            return ""
        top = float(getattr(field, "top", 0) or 0)
        try:
            near = [f for f in self.extract_fields()
                    if f.key != field.key and abs(float(getattr(f, "top", 0) or 0) - top) <= 60]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_date_beside_signature")
            return ""
        if not any(re.search(r"(?i)\bsignature\b|^\W*full (?:legal )?name\b", str(f.label or "")) for f in near):
            return ""
        today = date.today()
        if re.search(r"(?i)\bdd\W+mm\b", label):
            return today.strftime("%d/%m/%Y")
        return today.strftime("%m/%d/%Y") if re.search(r"(?i)\bmm\W+dd\b", label) else today.isoformat()

    def _agent_policy_plan(self, field: DetectedField) -> dict[str, Any] | None:
        signed_on = self._date_beside_signature(field)
        if signed_on:
            return {
                "status": "planned", "intent": "SIGNATURE_DATE", "action": "fill_date", "value": signed_on,
                "confidence": 1.0, "grounding_keys": [], "short_reason": "date beside a signature is today",
            }
        # V67: profile/contact identity has an authoritative local source and
        # must NEVER inherit policy intent from neighboring wrapper text.
        # Teamtailor exposed Visa Sponsorship in the same section as First Name
        # and the old policy-first order wrote ``Yes`` into name/email fields.
        # A PHONE EXTENSION IS LEFT EMPTY. Workday names it "Phone Number" like
        # the number itself; the policy wrote 5301234566 into
        # phoneNumber--extension, the site refused it, and the run looped.
        if not field.required and re.search(
            r"extension|\bext\b|durchwahl|dahili", str(getattr(field, "dom_id", "") or ""), re.I,
        ):
            return {"status": "planned", "intent": "PHONE_EXTENSION", "action": "skip_optional",
                    "value": "", "confidence": 0.99, "grounding_keys": [],
                    "short_reason": "no extension on a mobile number"}
        # THE DIAL BOX BY ITS ID. Workday's phoneNumber--countryPhoneCode is a
        # search prompt the extractor calls "Phone Number" (kind tel); it
        # already showed "Türkiye (+90)" and the subscriber number was typed
        # into it three times.
        if re.search(r"countryphonecode|phonecountrycode|dialcode|phone_?code", str(getattr(field, "dom_id", "") or ""), re.I):
            shown = str(field.value or "")
            return {"status": "planned", "intent": "PHONE_COUNTRY_CODE", "action": "select_option",
                    "value": shown if applicant.phone_country().is_row(shown) else applicant.phone_country().dial_label,
                    "confidence": 0.99, "grounding_keys": ["phone_country_code"],
                    "short_reason": "dial code of the applicant's number"}
        profile_kind = self._semantic_profile_kind(field)
        if profile_kind and profile_kind not in {"gender", "sex"}:
            return None
        if profile_kind:
            # The label says gender; only gender ROWS make it the profile's.
            # choose_answer already lifts the lock for "Is your gender identity
            # the same as...?" (Yes/No); here it stayed, so Capgemini's "I give
            # my explicit consent ... information about my gender" (No/Yes)
            # got no policy at all, the profile's "Male" was refused by the
            # guard, and the model answered the consent "No" -- which keeps
            # "How do you identify?" disabled.
            from ..utils import canonical_gender

            gender_field = field
            if field.kind in STRUCTURED_KINDS and not field.options:
                try:
                    gender_field = self._agent_prepare_field(field)
                except Exception:
                    gender_field = field
            rows = list(gender_field.options or [])
            if not rows or any(canonical_gender(row) in {"male", "female"} for row in rows):
                return None
            field = gender_field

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
        # THE DIAL HALF OF A PHONE WIDGET NEEDS NO LABEL TO BE ITSELF.
        # Rippling labels it "Search" and mounts it on "+1 US", so it
        # classified as UNKNOWN, no policy ever saw it, and the question
        # travelled to the model and then to a human -- while the Turkish
        # number went in beside an American dial code. Shape decides here.
        # ...but a No/Yes list is no dial list: EY's "Are you an EY alumni?"
        # beside the phone got "+90" (2026-12-12).
        from ..ai.form_agent_v2 import _options_are_boolean as _boolean_rows
        if intent == "UNKNOWN" and not (policy_options and _boolean_rows(policy_options)) \
                and self._is_phone_dial_field_runtime(policy_field):
            intent = "PHONE_COUNTRY_CODE"
        # "Select all fields you have experience with" takes every row; the
        # model ticked one (ai/skill_checklist.py). Shape and wording, any intent.
        every_skill = skill_checklist_value(
            str(policy_field.label or ""), policy_options,
            "multiselect" if getattr(policy_field, "multiple", False) else policy_field.kind,
        )
        if every_skill:
            return {
                "status": "planned", "intent": "SKILL_CHECKLIST",
                "action": "select_option", "value": every_skill,
                "confidence": 0.99, "grounding_keys": ["profile"],
                "short_reason": "skill checklist; claim every offered area",
            }
        # A SANCTIONS SCREEN LISTS PLACES HE IS NOT FROM. Databricks: "Citizen
        # or permanent resident of Cuba, Iran, North Korea, or Syria / resident
        # of Crimea... / resident of Russia or Belarus / None of the above".
        # Every row but the last is a status the applicant does not hold.
        if policy_options:
            none_row = next((o for o in policy_options if re.match(r"(?i)^\s*none of the above\b", str(o))), None)
            others = [str(o) for o in policy_options if str(o) != str(none_row or "") and str(o).strip()]
            sanctioned = r"\b(cuba|iran|north korea|syria|crimea|donetsk|luhansk|zaporizhzhia|kherson|russia|belarus|venezuela|sudan|myanmar)\b"
            if none_row and others and all(re.search(sanctioned, o, re.I) for o in others) \
                    and not any(item.mentioned_in(o) for item in applicant.own_countries() for o in others):
                return {
                    "status": "planned", "intent": "SANCTIONS_SCREEN",
                    "action": "select_option", "value": str(none_row),
                    "confidence": 0.99, "grounding_keys": ["citizenship", "residence"],
                    "short_reason": "no listed status applies to the applicant's citizenship or residence",
                }
        experience_yes = experience_question_yes(
            str(policy_field.label or ""), policy_options, policy_field.kind,
        )
        if experience_yes:
            return {
                "status": "planned", "intent": "TOOL_EXPERIENCE",
                "action": "select_option", "value": experience_yes,
                "confidence": 0.97, "grounding_keys": ["profile"],
                "short_reason": "tool/method experience question; closest real experience carries over",
            }
        start_part = self._start_date_part_plan(policy_field, policy_options)
        if start_part:
            return start_part
        if intent == "UNKNOWN":
            return None
        # The reason for leaving is the applicant's own stated sentence
        # (facts.reason_for_leaving), not a row fact; its policy answers it.
        if intent.startswith("WORK_HISTORY_") and intent != "WORK_HISTORY_REASON_LEAVING":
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
                # ...but a label that names its own period or component keeps
                # it: q.beyond's "Desired monthly gross" borrowed "p.a." and
                # "Desired salary (variable)" borrowed "(fix)" from the box
                # beside it, and both went out 23500 (2026-11-20).
                if not re.search(
                    r"(?i)\b(?:month\w*|monthly|annual\w*|yearly|p\.?\s?a\.?|per (?:year|annum|month|hour)|hour\w*"
                    r"|variable|bonus|commission|fix(?:ed)?|base)\b|\bmonat|\bjahr",
                    policy_question,
                ):
                    # The component is the label's to name: Zifo's neighbour
                    # "Please confirm any bonus or benefits" made the expected
                    # salary "0" (2026-12-22).
                    beside = re.sub(r"(?i)\b(?:variable|bonus\w*|commission|provision)\b", " ",
                                    self._without_other_questions(policy_field)[:900])
                    policy_question = f"{policy_question} {beside}".strip()
            plan=plan_from_profile_object(
                intent, options=policy_options,
                profile=self.answer_engine.profile, job=self.job, required=policy_field.required,
                question=policy_question, profile_data=dict(self.profile_data or {}),
                kind="multiselect" if getattr(policy_field, "multiple", False) else policy_field.kind,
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
            # ...unless the box is named after a year of their life: "Year
            # Completed" of the degree became this year (H-FARM, 2026-12-12).
            if calendar_part and re.search(
                r"(?i)\b(?:complet\w*|graduat\w*|finish\w*|attend\w*|obtained|awarded|birth|start year|end year|year of)\b",
                str(policy_field.label or ""),
            ):
                calendar_part = ""
            # THE DAY BOX OF THE SAME DATE. Month and year became today's, "Day"
            # took the first row: "December 1" on the 25th (Oracle, 2026-12-25).
            day_rows = [str(o).strip().lstrip("0") for o in (policy_options or []) if str(o).strip().isdigit()]
            if (not calendar_part and intent == "START_AVAILABILITY" and 28 <= len(day_rows) <= 31
                    and day_rows == [str(n) for n in range(1, len(day_rows) + 1)]
                    and re.search(r"(?i)\bday\W*$", str(policy_field.label or ""))):
                calendar_part = "day"
            if calendar_part:
                today = date.today()
                wanted = (
                    str(today.year) if calendar_part == "year"
                    else str(today.day) if calendar_part == "day"
                    else today.strftime("%B")
                )
                match = find_option(wanted, policy_options) if calendar_part != "day" else next(
                    (o for o in policy_options if str(o).strip().lstrip("0") == wanted), None)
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
            # A VIRTUAL DIAL LIST SHOWS ONE ROW UNTIL IT IS SEARCHED. Rippling
            # renders "+247 AC - Ascension Island" and nothing else until the
            # box is typed into, so "+90 is not among the options" was read as
            # "+90 does not exist" and the plan was thrown away. The country is
            # a profile fact; the executor types and picks the row.
            if (
                intent == "PHONE_COUNTRY_CODE"
                and policy_options
                and not self._dial_option_plan(intent, policy_options)
            ):
                plan = plan_from_profile_object(
                    intent, options=[],
                    profile=self.answer_engine.profile, job=self.job,
                    required=policy_field.required, question=policy_question,
                    profile_data=dict(self.profile_data or {}),
                )
                if plan:
                    policy_options = []
                    plan["short_reason"] = "dial code searched in a virtual list"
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
            )) or bool(re.search(r"(?i)\b(?:mm|dd|yyyy)\b", str(getattr(policy_field, "placeholder", "") or "")))
            if plan and intent == "START_AVAILABILITY" and date_shaped:
                value = normalize_text(str(plan.get("value") or ""))
                if value in {"immediately", "immediate", "now", "as soon as possible", "asap"}:
                    plan["action"] = "fill_date" if policy_field.kind == "date" else "fill_text"
                    # Today in the box's own format (MM/DD/YYYY on Hirebridge);
                    # a native date input still gets ISO.
                    from .common import _format_birth_date_for_field
                    plan["value"] = _format_birth_date_for_field(
                        date.today().isoformat(), policy_field, str(getattr(self.job, "location", "") or ""))
                    plan["short_reason"] = "immediate availability mapped to today's date"
                elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(plan.get("value") or "").strip()) \
                        and str(getattr(policy_field, "input_type", "") or "").lower() != "date":
                    # An ISO date in a TEXT box is retyped in the box's format.
                    from .common import _format_birth_date_for_field
                    plan["value"] = _format_birth_date_for_field(
                        str(plan["value"]).strip(), policy_field, str(getattr(self.job, "location", "") or ""))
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
            from ..ai.form_agent_v2 import _options_are_boolean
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
        # Quento: the model echoed the question in front of its choice
        # ("Are you eligible ...? YES"); the radio write failed and the legal
        # gate did not see a Yes. The option is what follows the echo.
        label=str(field.label or "").strip()
        if label and len(value) > len(label) and value.casefold().startswith(label.casefold()):
            tail=value[len(label):].strip(" :,;-–—?")
            if tail:
                value=tail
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
        # An explanation box refuses a bare yes/no whatever the intent says:
        # the shape of the answer is what is wrong with it. The sponsorship
        # policy wrote "Yes" into "...authorized to work there? (If you require
        # visa sponsorship ..., please provide a brief explanation.)".
        # A LEGAL-STATUS QUESTION IN A TEXT BOX GETS THE STANDING AS A SENTENCE.
        # VOIS: "Are you eligible to work in Romania, or would you need a work
        # permit?" -- a bare Yes was refused below and nothing else answered,
        # so the job stopped (2026-11-17). The legal reader decides the facts.
        if (
            (is_boolean_intent(intent) or is_bare_boolean(value))
            and field.kind in {"text", "textarea"}
            and not field.options
        ):
            try:
                from ..ai.legal_claim import read_legal_claim, PERMIT_NEEDED, RIGHT_TO_WORK
                claim = read_legal_claim(field.label, field.context_text[:300])
            except Exception:  # noqa: BLE001
                claim = None
            if claim is not None and claim.topic in {PERMIT_NEEDED, RIGHT_TO_WORK}:
                country = str(claim.country or "").strip()
                place = country.replace("_", " ").title() if country else "the country of this role"
                if applicant.work_authorized_in(country):
                    value = (f"I am {applicant.citizen_phrase()} and fully authorized to work in {place}; "
                             "no work permit is needed.")
                else:
                    value = applicant.permit_need_sentence(place)
                plan["value"] = value
                print(f"      [LEGAL-PROSE] {field.label[:44]}: durum cümleyle yazılıyor")
        if (
            (is_boolean_intent(intent) or is_bare_boolean(value))
            and field.kind in {"text", "textarea"}
            and not field.options
            and len(normalize_text(value).split()) <= 2
            and not bare_no_is_asked_for(field.label, value)
        ):
            prompt = normalize_text(f"{field.label} {field.context_text[:200]}")
            if asks_for_detail(f"{field.label} {field.context_text[:200]}") or any(token in prompt for token in (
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

        # A BARE COUNT IS NOT AN ANSWER TO "...? PLEASE ALSO DETAIL ...".
        # Long View's textarea asked for years AND the transferable experience
        # behind them, and received "3". Refused here, the field model writes
        # the prose -- number first, as every year question requires.
        if (
            field.kind == "textarea"
            and re.fullmatch(r"\d+(?:[.,]\d+)?\+?", value)
            and asks_for_detail(field.label)
        ):
            print(
                f"      [SHAPE-GUARD] {field.label[:44]}: açıklama isteyen soruya "
                f"çıplak sayı yazılmayacak ({value[:20]})"
            )
            obs.event(
                "field.shape_rejected", level="WARNING",
                field=field.key, label=field.label, kind=field.kind,
                intent=intent, value=value, reason="bare_count_into_detail_prompt",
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
