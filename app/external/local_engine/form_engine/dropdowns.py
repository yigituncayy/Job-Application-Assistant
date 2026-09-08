"""Option lists: native selects, listboxes and virtualized menus.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from .... import obs
from ..utils import find_option
from ..probe import eval_deep
from ..utils import normalize_text
from ..utils import semantic_search_terms
from playwright.sync_api import Locator
import re
from .constants import FormEngineConstants


class DropdownMixin(FormEngineConstants):
    """Option lists: native selects, listboxes and virtualized menus."""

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

    def _real_dropdown_options(self, target: Locator | None = None) -> list[str]:
        """Visible suggestion rows, without the widget's own status rows."""
        try:
            rows = self._visible_dropdown_option_texts(target)
        except Exception:
            return []
        return [
            item for item in rows
            if str(item).strip()
            and not self._DROPDOWN_PLACEHOLDER_RX.match(normalize_text(item))
            and not self._DROPDOWN_EMPTY_ROW_RX.search(normalize_text(item))
        ]

    def _wait_for_real_dropdown_options(
        self, budget_ms: int = 2400, target: Locator | None = None
    ) -> list[str]:
        """Block until the suggestion list actually has entries, or time out.

        The whole point of this method: a network-backed city/location widget
        answers with a "Loading" row first. Treating that as "no options" and
        moving on is what left an uncommitted city in the box.

        ``target`` restricts the read to THAT control's own popup. Without it
        the wait ends the instant anything option-shaped is visible anywhere on
        the page -- and Teamtailor's site navigation is option-shaped, so the
        address box "found" ['Start', 'Job', 'Data og privatliv', 'Administrer
        cookies'] in zero milliseconds, every spelling, while the Google Places
        list it had just asked for was still on its way.
        """
        import time as _time

        deadline = _time.monotonic() + max(0.2, budget_ms / 1000.0)
        step = 80
        while _time.monotonic() < deadline:
            self._check_cancelled()
            options = self._real_dropdown_options(target)
            if options:
                return options
            self.page.wait_for_timeout(step)
            step = min(240, step + 40)
        return self._real_dropdown_options(target)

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
            if self._await_dropdown_commit(target, answer):
                return True

        # The list is real but no alias matched exactly. Accept a row that
        # clearly contains what was searched for -- the answer ("Istanbul, TUR"
        # for "Istanbul"), or the term the list was actually built from. A
        # places API answers "Istanbul" with "Istanbul, Turkey" and never with
        # the applicant's full street address, so requiring the answer here
        # meant a perfectly good row was refused and the next spelling tried.
        wanted = normalize_text(answer)
        searched = normalize_text(term) if len(str(term or "")) >= 4 else ""
        contained = [
            item for item in options
            if (wanted and wanted in normalize_text(item))
            or (searched and searched in normalize_text(item))
        ]
        if contained:
            choice = min(contained, key=len)
            if self._click_visible_dropdown_choice(target, choice, [choice]):
                if self._await_dropdown_commit(target, choice):
                    print(
                        f"      [AUTOCOMPLETE] {answer[:40]} -> "
                        f"listeden seçildi: {choice[:60]}"
                    )
                    return True
            return False
        return None

    def _await_dropdown_commit(
        self, target: Locator, expected: str, budget_ms: int = 900
    ) -> bool:
        """A clicked row is not a selection until the widget has answered.

        Teamtailor's address box asks a places API for the details of the row
        that was clicked and only then writes "Istanbul, Turkey" and its
        coordinates. Checking 110ms later read the text the engine had TYPED
        and called that the commit -- the same text an unselected box shows.
        """
        import time as _time

        deadline = _time.monotonic() + max(0.1, budget_ms / 1000.0)
        while True:
            self.page.wait_for_timeout(120)
            if self._dropdown_choice_committed(target, expected):
                return True
            if _time.monotonic() >= deadline:
                return False

    @staticmethod
    def _dropdown_aliases(answer: str) -> list[str]:
        return semantic_search_terms(answer)

    def _own_popup_option_texts(self, target: Locator) -> list[str] | None:
        """Rows of the popup THIS control opened, or None if it owns none.

        A page-wide sweep cannot tell a suggestion list from a navigation bar.
        Teamtailor's address box owns ``#...-location-listbox`` by
        ``aria-controls``; reading that, and only that, is the difference
        between five Google Places rows and the site menu.

        ``[]`` means "its list is closed / empty" and is an answer. ``None``
        means the control names no list and none sits against it, which is the
        caller's cue to fall back to the document-wide read.
        """
        rows = eval_deep(
            target,
            r"""
            (control, cfg) => {
              const NS=window.__EAA;
              const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
              const visible=el=>{
                if(!el) return false;
                const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                return r.width>0 && r.height>0
                  && st.display!=='none' && st.visibility!=='hidden'
                  && el.getAttribute('aria-hidden')!=='true';
              };
              const controlsId=control.getAttribute?.('aria-controls')
                ||control.getAttribute?.('aria-owns')||'';
              const owned=controlsId
                ? (NS.deepQueryAll('#'+CSS.escape(controlsId))[0]||null)
                : null;
              let root=owned;
              if(!root){
                // No name for its list: accept the nearest option container
                // that TOUCHES the control. A header menu matching the same
                // selectors is metres away and is not this control's popup.
                const cr=control.getBoundingClientRect();
                const near=NS.deepQueryAll(cfg.containers)
                  .filter(visible)
                  .filter(el=>{
                    if(el.contains(control)) return false;
                    const r=el.getBoundingClientRect();
                    const gap=Math.max(cr.top-r.bottom, r.top-cr.bottom, 0);
                    const overlap=Math.min(r.right,cr.right)-Math.max(r.left,cr.left);
                    return gap<=cfg.gap && overlap>0;
                  })
                  .sort((a,b)=>{
                    const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                    return (Math.abs(ar.top-cr.bottom)+Math.abs(ar.left-cr.left))
                      -(Math.abs(br.top-cr.bottom)+Math.abs(br.left-cr.left));
                  });
                root=near[0]||null;
                if(!root) return null;
              }
              if(!visible(root)) return [];
              const isRow=el=>{
                const tag=el.tagName.toLowerCase();
                return tag.includes('-') && /-(option|item|row)$/.test(tag);
              };
              const matched=NS.deepQueryWithin(root, cfg.rows)
                .concat(NS.deepQueryWithin(root, '*').filter(isRow))
                .filter(visible).slice(0,1200);
              // A ROW IS A NODE THAT SAYS SOMETHING.
              //
              // Lucca draws a flag in every dial row:
              // <img class="phoneNumber-option-flag"> matches [class*=option],
              // so the innermost-node rule below discarded the div that reads
              // "Türkiye (+90)" in favour of the image inside it -- seven rows
              // read as seven empty strings, and a list that was open with the
              // answer visible in it reported no options at all.
              const speaking=matched.filter(el=>NS.rowText(el, 200));
              const spoken=speaking.length ? speaking : matched;
              // The root itself is the list when it renders bare rows.
              const pool=spoken.length ? spoken
                : Array.from(root.children||[]).filter(visible);
              const nodes=pool.filter(
                el=>!pool.some(other=>other!==el && el.contains(other))
              );
              // A COUNTRY LIST IS 250 ROWS, AND EACH ROW IS THREE NODES
              // (the option, its value div, its flag image). The old caps --
              // 400 nodes, 120 texts -- cut the alphabet around K and S, so
              // "Türkiye (+90)" was never in the list Python matched against
              // and a picker with every row on screen was answered by typing.
              const out=[];
              for(const node of nodes){
                const text=NS.rowText(node, 200);
                if(text && !out.includes(text)) out.push(text);
                if(out.length>=400) break;
              }
              return out;
            }
            """,
            {
                "rows": self._OPTION_ROW_SELECTORS,
                "containers": self._OPTION_CONTAINER_SELECTORS,
                "gap": self.OPTION_CONTAINER_MAX_GAP_PX,
            },
            default=None,
        )
        if rows is None:
            return None
        return [str(x) for x in rows if str(x).strip()]

    def _visible_dropdown_option_texts(self, target: Locator | None = None) -> list[str]:
        if target is not None:
            try:
                owned = self._own_popup_option_texts(target)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_own_popup_option_texts")
                owned = None
            if owned is not None:
                return owned
        try:
            values = eval_deep(
                self._scope,
                r"""
                () => {
                  const NS=window.__EAA;
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const visible=el=>{
                    if(!el) return false;
                    const r=el.getBoundingClientRect(), st=getComputedStyle(el);
                    return r.width>0 && r.height>0
                      && st.display!=='none' && st.visibility!=='hidden';
                  };
                  // AN OPEN MENU CAN BE IN A SHADOW ROOT.
                  //
                  // This read used document.querySelectorAll, so on a
                  // web-component ATS every dropdown reported no options at
                  // all: "Dropdown eşleşmedi/seçilemedi: Istanbul;
                  // seçenekler=[]" against a list that was open on screen
                  // with the answer visible in it. Three required screening
                  // questions on a live SmartRecruiters form were unanswerable
                  // for the same reason.
                  const matched=NS.deepQueryAll(
                    '[role="option"],[role="menuitem"],[role="listbox"] li,'
                    +'[data-automation-id*="option"],[data-value],'
                    +'[class*="option" i],[class*="dropdown" i] li,'
                    +'[class*="menu" i] li,'
                    // Lever renders each city as <div class="dropdown-location">
                    // inside <div class="dropdown-results">; no li, no role,
                    // so every selector above missed the entire list.
                    +'[class*="dropdown-results" i] > *,[class*="dropdown-item" i],'
                    +'[class*="dropdown-location" i],[class*="suggestion" i] li,'
                    +'[class*="typeahead" i] li,[class*="autocomplete" i] li,'
                    // A design system names its own rows: <spl-dropdown-item>,
                    // <vaadin-item>, <md-menu-item>. The class-based patterns
                    // above never see them, because the class lives inside the
                    // component. The custom-element naming convention does.
                    +'[role="listbox"] > *,'
                    +'*[class*="listbox" i] > *'
                  ).concat(
                    NS.deepQueryAll('*').filter(el => {
                      const tag = el.tagName.toLowerCase();
                      return tag.includes('-') && /-(option|item|row)$/.test(tag);
                    })
                  ).filter(visible).slice(0,1200);
                  // Innermost matches only: a wrapper that contains another
                  // candidate is the list, and its innerText is every row
                  // glued into one unmatchable blob. Only nodes that SAY
                  // something compete: a flag image inside a row matches the
                  // same selectors and would win as the innermost node.
                  const speaking=matched.filter(el=>NS.rowText(el, 200));
                  const pool=speaking.length ? speaking : matched;
                  const nodes=pool.filter(
                    el=>!pool.some(other=>other!==el && el.contains(other))
                  );
                  const out=[];
                  for(const node of nodes){
                    const text=NS.rowText(node, 200);
                    if(text && !out.includes(text)) out.push(text);
                    if(out.length>=400) break;
                  }
                  return out;
                }
                """,
                default=[],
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
        visible = self._visible_dropdown_option_texts(target)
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
            return bool(eval_deep(
                target,
                r"""
                (control, wanted) => {
                  // The list, the rows and the row's own text can each be in a
                  // different shadow root; every read below used to stop at the
                  // first boundary. On a live SmartRecruiters screening page
                  // the open list held exactly one row -- "LinkedIn", the
                  // answer -- and this returned "no rows".
                  const NS=window.__EAA;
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
                  const owned=controlsId
                    ? (NS.deepQueryAll('#'+CSS.escape(controlsId))[0]||null)
                    : null;
                  const containers=NS.deepQueryAll(
                    '[role="listbox"],[role="menu"],[data-radix-popper-content-wrapper],'
                    +'[class*="popover" i],[class*="dropdown" i],[class*="select-menu" i],'
                    +'[class*="menu-list" i],[class*="autocomplete" i]'
                  ).filter(visible);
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
                  const isRow=el=>{
                    const tag=el.tagName.toLowerCase();
                    return tag.includes('-') && /-(option|item|row)$/.test(tag);
                  };
                  const matched=(roots.length ? roots : [document.body])
                    .flatMap(root=>NS.deepQueryWithin(root, selectors)
                      .concat(NS.deepQueryWithin(root, '*').filter(isRow)))
                    .filter(visible).slice(0,1200);
                  // A row is a node that says something: the flag image inside
                  // Lucca's dial row matches [class*=option] too, and as the
                  // innermost node it made every row unclickable.
                  const speaking=matched.filter(el=>NS.rowText(el, 200));
                  const pool=speaking.length ? speaking : matched;
                  const nodes=pool.filter(
                    el=>!pool.some(other=>other!==el && el.contains(other))
                  );
                  const w=norm(wanted);
                  const scored=nodes.map(el=>{
                    const t=norm(NS.rowText(el, 200));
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
                  // WHAT THE BOX SAID BEFORE THE CLICK IS THE CONTROL GROUP.
                  //
                  // A search box shows typed text, so its value alone never
                  // proved a selection. It proves one the moment it CHANGES to
                  // the row that was clicked: nobody typed "Türkiye (+90)"
                  // into it, the widget wrote it.
                  control.setAttribute(
                    'data-eaa-value-before-click', clean(control.value||'')
                  );
                  control.setAttribute(
                    'data-eaa-option-click-receipt',
                    NS.rowText(picked, 200)||clean(wanted)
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
                default=False,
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
                    node.removeAttribute('data-eaa-value-before-click');
                    return true;
                  };
                  // THE VALUE CHANGED INTO THE ROW WE CLICKED.
                  //
                  // Lucca's picker keeps its panel OPEN after a selection, and
                  // the "wait for the popup to close" rule below therefore
                  // rejected a committed row: the next strategy clicked the
                  // same row again and toggled the prefix back to empty. A
                  // value that differs from what stood there before the click
                  // and equals the clicked row was written by the widget.
                  const before=norm(node.getAttribute?.('data-eaa-value-before-click')||'');
                  const nowValue=norm(node.value);
                  // The box need not repeat the row word for word: Lucca's
                  // picker writes "Türkiye" for the row "Türkiye (+90)". What
                  // matters is that the click CHANGED it into that row.
                  if(clicked && nowValue && nowValue!==before
                     && matches(nowValue)) return accept(clicked);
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
                # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
                # 70ms was not enough on Lucca's picker: the check said no,
                # the next strategy clicked the same row again, and the
                # second click TOGGLED the selection back off.
                if self._await_dropdown_commit(target, answer):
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
        exact_choice = find_option(answer, list(known_options or []))
        if exact_choice:
            aliases = [exact_choice, *aliases]
        if phone_dial:
            # THE DIGITS ARE WHAT A DIAL FILTER MATCHES.
            #
            # The row's own name is what a RENDERED list matches, and it stays
            # in the list below for the click. But Lucca's picker answers
            # "Türkiye (+90)" with "We couldn't find any results" and answers
            # "90" with the row itself, so the digits are typed first -- as the
            # applicant does by hand.
            aliases = ["90", "+90", *aliases, "Turkey", "Türkiye", "Turkiye"]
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
            # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
            # 70ms was not enough on Lucca's picker: the check said no,
            # the next strategy clicked the same row again, and the
            # second click TOGGLED the selection back off.
            if self._await_dropdown_commit(target, answer):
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
                    # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
                    # 70ms was not enough on Lucca's picker: the check said no,
                    # the next strategy clicked the same row again, and the
                    # second click TOGGLED the selection back off.
                    if self._await_dropdown_commit(target, answer):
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
                    # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
                    # 70ms was not enough on Lucca's picker: the check said no,
                    # the next strategy clicked the same row again, and the
                    # second click TOGGLED the selection back off.
                    if self._await_dropdown_commit(target, answer):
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
                # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
                # 70ms was not enough on Lucca's picker: the check said no,
                # the next strategy clicked the same row again, and the
                # second click TOGGLED the selection back off.
                if self._await_dropdown_commit(target, answer):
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
                # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
                # 70ms was not enough on Lucca's picker: the check said no,
                # the next strategy clicked the same row again, and the
                # second click TOGGLED the selection back off.
                if self._await_dropdown_commit(target, answer):
                    return True

        try:
            self.page.keyboard.press("Escape")
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_select_virtualized_dropdown")
        return False
