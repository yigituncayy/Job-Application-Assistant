"""Option lists: native selects, listboxes and virtualized menus.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant

from ..dom_utils import clear_of_cover
from .... import obs
from ..utils import canonical_city_option
from ..utils import find_option
from ..probe import eval_deep
from ..probe.deep_dom import deep_script
from ..utils import normalize_text
from ..utils import semantic_search_terms
from playwright.sync_api import Locator
import re
import json
from .constants import FormEngineConstants



def _says_less(answer: str, row: str) -> bool:
    """The row drops words the answer says: "Assistant" for a full job title."""
    said = {w for w in normalize_text(answer).split() if len(w) >= 3}
    return len(said) >= 2 and bool(said - set(normalize_text(row).split()))

class DropdownMixin(FormEngineConstants):
    """Option lists: native selects, listboxes and virtualized menus."""

    def _select_owned_button_listbox(self, target: Locator, answer: str) -> bool | None:
        """Finite button menus: one open, one exact row click, then verify.

        None delegates unsupported widgets. A recognized menu never falls into
        the typeahead spelling ladder; it has no editable query to type into.
        """
        meta = target.evaluate("e=>({tag:e.tagName,popup:e.getAttribute('aria-haspopup'),expanded:e.getAttribute('aria-expanded')})")
        # Teamtailor draws a single choice as aria-haspopup="menu" over
        # role=menuitemradio rows (bridge351: "Immediately" never committed).
        if meta.get("tag") != "BUTTON" or meta.get("popup") not in {"listbox", "menu"}:
            return None
        if self._button_flag_shows_home(target, answer):
            return True
        if self._dropdown_choice_committed(target, answer):
            if meta.get("expanded") == "true":
                target.press("Escape", timeout=700)
            return True
        if meta.get("expanded") != "true":
            target.click(timeout=1500)
        self.page.wait_for_timeout(100)
        self._scope.evaluate("() => new Promise(r=>{requestAnimationFrame(r);setTimeout(r,100)})")
        ids = (target.get_attribute("aria-controls") or target.get_attribute("aria-owns") or "").split()
        if len(ids) != 1:
            return None
        popup = self._scope.locator('[id=' + json.dumps(ids[0]) + ']')
        if popup.count() != 1 or not popup.is_visible():
            return None
        # Some buttons open a searchable prompt. They still need the normal
        # query/virtualization path, including Workday's hierarchical prompts.
        if popup.locator('input:not([type="hidden"]):not([readonly]),[contenteditable="true"]').count():
            return None
        options = popup.locator('[role="option"]:not([aria-disabled="true"]),[role="menuitemradio"]:not([aria-disabled="true"])')
        rows = options.all_text_contents()
        choice = find_option(answer, rows)
        if choice is None:
            self._safe_escape()
            return False
        # The row is known by its place: SmartRecruiters' dial rows (flag, name and code in
        # nested nodes) did not match their own text again and +44 stayed (2026-12-28).
        if rows.count(choice) != 1:
            return False
        matching = options.nth(rows.index(choice))
        try:
            matching.click(timeout=1500)
        except Exception as _obs_exc:  # noqa: BLE001
            # THE ROW IS THERE, THE CLICK DID NOT LAND. ~20 Workday jobs in
            # 10-29..11-01 stopped on "Locator.click: Timeout 1500ms" for a
            # resolved row (Degree, Overall, legally authorized, non compete):
            # the menu's row sits below the popup's scroll edge. Bring it into
            # the list's view and press it; the commit check still decides.
            obs.swallowed(_obs_exc, "_select_owned_button_listbox.click")
            try:
                matching.evaluate("el => el.scrollIntoView({block: 'center'})")
                self.page.wait_for_timeout(150)
                matching.click(timeout=2500)
            except Exception as _obs_exc2:  # noqa: BLE001
                obs.swallowed(_obs_exc2, "_select_owned_button_listbox.click_retry")
                matching.evaluate("el => el.click()")
        if self._await_dropdown_commit(target, choice):
            return True
        # A dial button shows the code alone: "+90" for the row "Türkiye +90".
        code = re.search(r"\+\d{1,4}\b", choice)
        shown = " ".join((target.inner_text(timeout=700) or "").split())
        return bool(code and re.search(re.escape(code.group(0)) + r"(?!\d)", shown))

    def _button_flag_shows_home(self, target: Locator, answer: str) -> bool:
        """A country button drawn as a flag alone already says Türkiye.

        Tally's phone country button holds only <img alt="TR flag"
        src="/images/flags/tr.svg">: no text, so the committed +90 read as
        "not accepted" and the run went to a human three times.
        """
        from ..country_names import is_home_country, home_country_js

        if not is_home_country(str(answer or "")):
            return False
        try:
            return bool(target.evaluate(
                "node => {" + home_country_js() + r"""
                  const said = [node.innerText || ''];
                  for (const el of node.querySelectorAll('img,svg,[title],[aria-label]')) {
                    said.push(el.getAttribute('alt') || el.getAttribute('title') || el.getAttribute('aria-label') || '');
                    const src = el.getAttribute('src') || '';
                    const code = src.match(/(?:^|\/)([a-z]{2})\.(?:svg|png|webp)(?:$|\?)/i);
                    if (code) said.push(code[1]);
                  }
                  return said.some(s => {
                    const t = String(s).replace(/\bflag\b/ig, '').trim();
                    return t && isHomeCountry(t, t);
                  });
                }"""
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_button_flag_shows_home")
            return False

    def _owned_row_hittable(self, target: Locator) -> bool:
        """Does a click on this control's first list row reach that row?"""
        return bool(eval_deep(
            target,
            r"""
            (control) => {
              const NS=window.__EAA;
              const ids=[control.getAttribute('aria-controls'), control.getAttribute('aria-owns')]
                .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean);
              const root=control.getRootNode?.();
              const list=ids.map(id=>(root && root.getElementById ? root.getElementById(id) : null)
                || NS.deepQueryAll('[id="'+__eaaEsc(id)+'"]')[0]).find(Boolean);
              if(!list) return false;
              const row=NS.deepQueryWithin(list,'[role="option"],[role="menuitem"],li').find(el=>NS.visible(el,2,2));
              if(!row) return false;
              const r=row.getBoundingClientRect();
              const hit=NS.hitAt(r.left+r.width/2, r.top+r.height/2);
              return !!hit && (hit===row || NS.containsDeep(row, hit) || NS.containsDeep(list, hit));
            }
            """,
            default=False,
        ))

    def _open_own_dropdown_toggle(self, target: Locator) -> bool:
        """Click this control's own arrow button; True when one was clicked.

        Some pickers open only from the button beside the box (UI5 value-help
        input on SuccessFactors: slot="icon", icon "slim-arrow-down"). The
        button is looked for in the smallest wrapper that holds no other
        answerable control, so a neighbour's arrow is never pressed.
        """
        marked = eval_deep(
            target,
            r"""
            (control) => {
              const NS=window.__EAA;
              NS.deepQueryAll('[data-eaa-dropdown-toggle]').forEach(e=>e.removeAttribute('data-eaa-dropdown-toggle'));
              const others=box=>NS.deepQueryWithin(box,'input,select,textarea,[role="combobox"]')
                .some(e=>e!==control && e.type!=='hidden' && !e.contains(control) && !control.contains(e)
                  && NS.visible(e, 2, 2));
              const sel='button,[role="button"],[aria-haspopup],[class*="arrow" i],[class*="chevron" i],'
                +'[class*="caret" i],[class*="toggle" i],[class*="dropdown" i],[icon*="arrow" i],[icon*="down" i]';
              const veto=/clear|remove|delete|reset|calendar|date|info|help|search|close|sil|temizle/i;
              let box=control;
              for(let depth=0; depth<5; depth++){
                const root=box.getRootNode?.();
                box=box.parentElement || (root && root.host) || null;
                if(!box || others(box)) return false;
                const hit=NS.deepQueryWithin(box, sel).find(e=>e!==control && !e.contains(control)
                  && NS.visible(e, 4, 4)
                  && !veto.test([e.getAttribute('aria-label'),e.getAttribute('title'),e.getAttribute('icon'),
                       e.innerText||''].join(' ')));
                if(hit){ hit.setAttribute('data-eaa-dropdown-toggle','1'); return true; }
              }
              return false;
            }
            """,
            default=False,
        )
        if not marked:
            return False
        try:
            self._scope.locator('[data-eaa-dropdown-toggle="1"]').first.click(timeout=1500)
            self.page.wait_for_timeout(120)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_own_dropdown_toggle")
            return False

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

    def _raw_dropdown_rows(self, target: Locator | None = None) -> list[str]:
        try:
            return list(self._visible_dropdown_option_texts(target) or [])
        except Exception:
            return []

    def _is_empty_verdict_row(self, row: str) -> bool:
        """"No options" / "Keine Ergebnisse": the list searched and is empty.

        Not "Loading" / "Type to search": those still owe an answer.
        """
        text = normalize_text(row)
        if not text:
            return False
        if self._DROPDOWN_EMPTY_ROW_RX.search(text):
            return True
        return bool(
            self._DROPDOWN_PLACEHOLDER_RX.match(text)
            and not self._DROPDOWN_PENDING_ROW_RX.match(text)
        )

    def _real_dropdown_options(
        self, target: Locator | None = None, *, raw: list[str] | None = None,
    ) -> list[str]:
        """Visible suggestion rows, without the widget's own status rows."""
        rows = self._raw_dropdown_rows(target) if raw is None else raw
        return [
            item for item in rows
            if str(item).strip()
            and not self._DROPDOWN_PLACEHOLDER_RX.match(normalize_text(item))
            and not self._DROPDOWN_EMPTY_ROW_RX.search(normalize_text(item))
        ]

    def _wait_for_real_dropdown_options(
        self, budget_ms: int = 2400, target: Locator | None = None, term: str = "",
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
        # THE LIST BEFORE THE SEARCH IS NOT THE ANSWER TO IT. Oracle's
        # cx-select paints its whole 498-row list first and filters after a
        # debounce; read at once, "Turkish, Ottoman" was not among the first
        # 400 rows and the row was declared missing. With a typed term, wait
        # (inside the same budget) for rows that carry it.
        stem = normalize_text(term)[:3] if term else ""
        latest: list[str] = []
        empty_since: float | None = None
        first_read: list[str] | None = None
        self._list_said_empty = False
        while _time.monotonic() < deadline:
            self._check_cancelled()
            raw = self._raw_dropdown_rows(target)
            options = self._real_dropdown_options(target, raw=raw)
            if options:
                empty_since = None
                if first_read is None:
                    first_read = list(options)
                latest = options
                # A short list counts as the answer once it has CHANGED: the
                # nine rows Revolut paints before its (slow) search returns
                # are not the result of "Other".
                if not stem or any(stem in normalize_text(o) for o in options[:3]) or (
                    len(options) <= 12 and options != first_read
                ):
                    return options
            # A LIST THAT SAID "NO OPTIONS" HAS ANSWERED.
            #
            # Greenhouse's School box shows "No options" 0.4 s after the term;
            # the loop read that as "not loaded yet" and sat out every budget
            # of the spelling ladder -- 47 s on one field, three recovery
            # rounds of 8 s each. Only the control's OWN popup counts, and the
            # verdict must hold for a moment: a debounced search may show it
            # before its "Loading" row.
            elif target is not None and raw and all(self._is_empty_verdict_row(r) for r in raw):
                now = _time.monotonic()
                empty_since = empty_since or now
                if now - empty_since >= self.EMPTY_VERDICT_HOLD_S:
                    self._list_said_empty = True
                    return []
            else:
                empty_since = None
            self.page.wait_for_timeout(step)
            step = min(240, step + 40)
        return self._real_dropdown_options(target) or latest

    def _pick_matching_option(
        self, target: Locator, answer: str, term: str, options: list[str]
    ) -> bool | None:
        """Commit the row that answers the question, or None if none does.

        None means "these rows do not contain the answer" -- which is the
        caller's cue that the list may not have searched yet. False means a row
        matched but the widget refused to commit it.
        """
        # Lever's real place rows include both a district and the city itself:
        # İstanbul, Fatih, İstanbul, TUR / İstanbul, TUR. Generic substring
        # similarity ties them and can click Fatih before the city fallback.
        place_rows: list[str] = []
        if target is not None and "," not in answer:
            try:
                place_rows = list(target.evaluate("e=>[...(e.parentElement?.querySelectorAll('.dropdown-location')||[])].filter(x=>x.getBoundingClientRect().height>0).map(x=>x.innerText.trim())") or [])
            except Exception as _obs_exc:  # noqa: BLE001 - a rerendered control has no rows to read
                obs.swallowed(_obs_exc, "_pick_matching_option.place_rows")
        if place_rows and "," not in answer:
            candidates = [row for row in place_rows
                          if normalize_text(row.split(',')[0]) == normalize_text(answer)]
            if candidates:
                parts = min(len(row.split(',')) for row in candidates)
                cities = [row for row in candidates if len(row.split(',')) == parts]
                if len(cities) != 1:
                    return False  # Two countries/cities remain ambiguous.
                choice = cities[0]
                return bool(self._click_visible_dropdown_choice(target, choice, [choice])
                            and self._await_dropdown_commit(target, choice))
        aliases = [answer, term, *self._dropdown_aliases(answer)]
        if self._click_visible_dropdown_choice(target, answer, aliases):
            if self._await_dropdown_commit(target, answer):
                return True
            # The row was found and clicked and the widget did nothing with it.
            # Some pickers are keyboard machines: walk to the row and Enter.
            if self._commit_option_by_keyboard(target, answer) and (
                self._await_dropdown_commit(target, answer)
            ):
                return True

        # The list is real but no alias matched exactly. Accept a row that
        # clearly contains what was searched for -- the answer ("Istanbul, TUR"
        # for "Istanbul"), or the term the list was actually built from. A
        # places API answers "Istanbul" with "Istanbul, Turkey" and never with
        # the applicant's full street address, so requiring the answer here
        # meant a perfectly good row was refused and the next spelling tried.
        wanted = normalize_text(answer)
        searched = normalize_text(term) if len(str(term or "")) >= 4 else ""
        # The same city in the list's own language: "Istambul, Turquia" is
        # the answer to "Istanbul" on a Portuguese form.
        city = canonical_city_option(answer)
        # A placeholder is no answer, and a two-letter answer is a word, not a
        # fragment: "No" took RINA's "No Selection" row six times (2026-12-24).
        def holds(needle: str, row: str) -> bool:
            if len(needle) < 4:
                return re.match(rf"{re.escape(needle)}\b", row) is not None
            return needle in row
        contained = [
            item for item in options
            if not self._PLACEHOLDER_RX.match(normalize_text(item))
            and ((wanted and holds(wanted, normalize_text(item)))
                 or (searched and searched in normalize_text(item))
                 or (city and canonical_city_option(item) == city))
        ]
        if city:
            # A ROW THAT MERELY CONTAINS THE CITY'S NAME IS ANOTHER PLACE.
            # Paylocity's address box offered "5030 Istanbul Pl, Washington, DC";
            # picked for "Istanbul", it filled County "District of Columbia",
            # Zip 20521-5030 and State DC for an applicant in Türkiye. The
            # row's first part must BE the city.
            contained = [
                item for item in contained
                if canonical_city_option(str(item).split(",")[0]) == city
            ]
        if contained:
            choice = min(contained, key=len)
            if self._click_visible_dropdown_choice(target, choice, [choice]):
                if self._await_dropdown_commit(target, choice) or (
                    self._commit_option_by_keyboard(target, choice)
                    and self._await_dropdown_commit(target, choice)
                ):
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
        pause = 30
        while True:
            self.page.wait_for_timeout(pause)
            pause = 120
            self._scope.evaluate("() => new Promise(r=>{requestAnimationFrame(r);setTimeout(r,100)})")
            if self._dropdown_choice_committed(target, expected):
                return True
            if _time.monotonic() >= deadline:
                return False

    def _other_row_committed(
        self, target: Locator, answer: str, known_options: list[str] | None
    ) -> str:
        """The listed row the control now shows, when it is not ``answer``."""
        options = [str(x) for x in list(known_options or []) if str(x).strip()]
        if len(options) < 2:
            return ""
        try:
            shown = str(target.evaluate("el => String(el.value || '')") or "").strip()
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_other_row_committed")
            return ""
        if not shown:
            return ""
        exact = [option for option in options if normalize_text(option) == normalize_text(shown)]
        wanted = find_option(answer, options)
        if not exact or not wanted or normalize_text(exact[0]) == normalize_text(wanted):
            return ""
        return exact[0]

    def _await_owned_popup_rows(self, target: Locator, budget_ms: int = 1500) -> bool:
        """An expanded control whose own list is not drawn yet is still loading.

        SuccessFactors' picklist says aria-expanded="true" on the click and
        fetches its rows from the server: measured live, the list named by
        aria-owns appeared 200-300ms later. Every strategy looked after 55ms,
        saw no rows, and moved on to typing -- which closes that list -- so
        seven readable rows were answered with "liste cevap verdi ama aranan
        satır yok". Wait only while the control itself says it is open and
        its named list has no rows yet.
        """
        import time as _time

        probe = r"""
            el => {
              if (el.getAttribute('aria-expanded') !== 'true') return 'closed';
              const ids=[el.getAttribute('aria-owns'), el.getAttribute('aria-controls')]
                .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean);
              if (!ids.length) return 'unnamed';
              const root=el.getRootNode();
              let named=false;
              for (const id of ids) {
                const list=(root.getElementById ? root.getElementById(id) : null)
                  || document.getElementById(id)
                  || window.__EAA.deepQueryAll('[id="' + __eaaEsc(id) + '"]')[0];
                if (!list) { named=true; continue; }
                // Slotted rows too (cosmos-select: <slot> inside the listbox).
                const rows=window.__EAA.deepQueryWithin(list,'[role="option"],[role="menuitem"],[role="treeitem"],[role="gridcell"],li');
                // Select2 names its rendered VALUE (<span id="...-container">)
                // in aria-controls: not a list, never going to fill.
                if (!rows.length && !list.matches('[role="listbox"],[role="menu"],[role="tree"],[role="grid"],ul,ol')) continue;
                named=true;
                const r=list.getBoundingClientRect();
                if (r.width>0 && r.height>0 && rows.length) return 'ready';
                // Ant/rc-select: the named list is a 0x0 screen-reader copy,
                // the drawn rows sit beside it in the same popup.
                if (rows.length && !(r.width>0 && r.height>0)) {
                  let up=list.parentElement;
                  for (let d=0; up && d<4; d++, up=up.parentElement) {
                    if (up.contains(el)) break;
                    const b=up.getBoundingClientRect();
                    if (!(b.width>0 && b.height>0)) continue;
                    if ([...up.querySelectorAll('[class*="option" i],[role="option"]')]
                        .some(o=>!list.contains(o) && o.getBoundingClientRect().height>0)) return 'ready';
                  }
                }
              }
              if (!named) return 'unnamed';
              // A list that SAYS it is loading is loading, typed or not:
              // Greenhouse's School fetches its catalogue on open.
              for (const id of ids) {
                const list=(root.getElementById ? root.getElementById(id) : null)
                  || document.getElementById(id)
                  || window.__EAA.deepQueryAll('[id="' + __eaaEsc(id) + '"]')[0];
                const box=list?.parentElement || list;
                if (box && (box.querySelector('[class*="loading" i],[aria-busy="true"]')
                    || /^(loading|searching|laden|chargement|cargando|yukleniyor)/i.test(String(box.innerText || '').trim()))) {
                  return 'loading';
                }
              }
              // AN EMPTY SEARCH BOX IS NOT LOADING. Greenhouse's Location is
              // an async react-select: open, empty, its listbox drawn with no
              // rows -- and it stays that way until something is typed.
              const typeable = el.tagName === 'INPUT' && !el.readOnly && !el.disabled
                && /^(list|both)$/i.test(el.getAttribute('aria-autocomplete') || '')
                && !String(el.value || '').trim();
              return typeable ? 'awaiting-input' : 'loading';
            }
        """
        started = _time.monotonic()
        deadline = started + max(0.1, budget_ms / 1000.0)
        while True:
            try:
                # A control that is gone is not loading. The default locator
                # wait (3 s) was spent on every join.com question whose option
                # click had already moved the form to the next one.
                state = str(target.evaluate(deep_script(probe), timeout=500) or "")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_await_owned_popup_rows")
                self._last_popup_state = ""
                return False
            self._last_popup_state = state
            if state not in {"loading", "awaiting-input"}:
                return state == "ready"
            now = _time.monotonic()
            if now >= deadline:
                return False
            # A server-fetched list (SuccessFactors) lands in 200-300 ms; an
            # empty search box waited the whole 1.5 s, three times per field.
            if state == "awaiting-input" and now - started >= self.AWAITING_INPUT_GRACE_S:
                return False
            self.page.wait_for_timeout(90)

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
              // THE ELEMENT A CONTROL NAMES MUST BE A LIST. Select2 puts the
              // id of its rendered value ("...-container", a <span> reading
              // "Please select") in aria-controls; read as the popup it held
              // no rows, the open results list beside it was never looked
              // at, and the typing ladder wrote "Sí", "Oui" into its search.
              const isList=el=>!!el && (el.matches('[role="listbox"],[role="menu"],[role="tree"],[role="grid"],ul,ol')
                || !!el.querySelector('[role="option"],[role="menuitem"],[role="treeitem"],li'));
              const namedIds=[control.getAttribute?.('aria-controls'), control.getAttribute?.('aria-owns')]
                .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean);
              // An id is unique only within its own root: every Red Bull
              // cosmos-select names "listbox", and the first one in the
              // document answered for all of them.
              const ownRoot=control.getRootNode?.();
              const named=namedIds.map(id=>(ownRoot && ownRoot.getElementById ? ownRoot.getElementById(id) : null)
                || NS.deepQueryAll('#'+(window.__eaaEsc||CSS.escape)(id))[0]||null);
              let owned=named.find(isList)||null;
              // A NAMED LIST DRAWN AT 0x0 IS THE SCREEN-READER COPY. Ant /
              // rc-select names "<id>_list" (height:0, overflow:hidden) and
              // draws the clickable rows beside it in the same popup
              // (.rc-virtual-list). Read as the list, it had no visible rows:
              // "Are you currently employed?" got no options and was left on
              // the highlighted first row, "Yes" (Service Global x5).
              if(owned && !visible(owned)){
                let up=owned.parentElement;
                for(let d=0; up && d<4; d++, up=up.parentElement){
                  if(up.contains(control)) break;
                  if(!visible(up)) continue;
                  const drawn=NS.deepQueryWithin(up, cfg.rows).filter(el=>!owned.contains(el) && visible(el) && NS.rowText(el,200));
                  if(drawn.length){ owned=up; break; }
                }
              }
              let root=owned;
              let viaProximity=false;
              // A CONTROL THAT NAMES ITS LIST, WHOSE LIST IS NOT DRAWN, HAS NO
              // ROWS YET. SuccessFactors' picklist owns "22:_listSelect" and
              // builds it ~300ms after the keystroke; the touching-container
              // read below found the Currency <select> above it instead, so
              // every search "answered" with one row of currency names in 0ms
              // and Türkiye/Turkey were never looked for in the real list.
              // A RADIX TRIGGER NAMES A STALE ID. onlyfy's Salutation says
              // aria-controls="radix-_r_q_" while its open portal list is
              // "radix-_R_qcb9...": open, with exactly one visible listbox on
              // the page, that listbox is its list.
              if(!root && namedIds.length && !named.some(Boolean) && control.getAttribute?.('aria-expanded')==='true'){
                const open=NS.deepQueryAll('[role="listbox"]').filter(el=>visible(el) && !el.contains(control));
                if(open.length===1) root=open[0];
              }
              if(!root && namedIds.length && !named.some(Boolean)) return [];
              // A LIST INSIDE THE CONTROL'S OWN COMPONENT IS ITS LIST. UI5's
              // suggestion popover lives in the ui5-input's shadow root and
              // names nothing; the proximity read below missed it and took the
              // site's header menu ("Your Career at Deloitte...") as the rows.
              if(!root){
                for(const host of NS.hostChain(control).slice(0,2)){
                  const own=NS.deepQueryWithin(host, '[role="listbox"],[role="menu"],[role="grid"]')
                    .filter(el=>!el.contains(control) && visible(el));
                  if(own.length){ root=own[0]; break; }
                }
              }
              // THE LIST THE CLICK SENT THE FOCUS INTO. Revolut's
              // input[type=button] names no list; opening it focuses the first
              // row of a bottom sheet that does not touch it, and the proximity
              // read below found one row ("Late 2027") of something else. Only
              // while THIS control says it is open: Revolut moves the focus to
              // the next box's list after a pick, and "2025" became "Other".
              if(!root && control.getAttribute?.('aria-expanded')==='true'){
                let a=document.activeElement;
                while(a && a.shadowRoot && a.shadowRoot.activeElement) a=a.shadowRoot.activeElement;
                let focusedList=a && a!==control && a.closest ? a.closest('[role="listbox"],[role="menu"]') : null;
                // ...or the popup's own search box, which names its list.
                if(!focusedList && a && a!==control && a.matches?.('input')){
                  const lid=(a.getAttribute('aria-controls')||a.getAttribute('aria-owns')||'').split(/\s+/)[0];
                  const named=lid ? (a.getRootNode().getElementById?.(lid)||document.getElementById(lid)) : null;
                  if(named && isList(named)) focusedList=named;
                }
                if(focusedList && !focusedList.contains(control) && visible(focusedList)) root=focusedList;
              }
              // THE LISTBOX IN THE CONTROL'S OWN WRAPPER. Google Careers'
              // Material autocomplete names its helper text (<p>) in
              // aria-controls; the real <ul role=listbox> is the sibling of the
              // input's label inside the same field wrapper. The proximity read
              // took the Address country list as "Major" rows (Afghanistan...).
              // Exactly one listbox in the nearest wrapper that holds one.
              if(!root){
                let up=control.parentElement;
                for(let d=0; up && d<5 && !root; d++, up=up.parentElement){
                  // The field's own wrapper ends where another field begins.
                  if([...up.querySelectorAll('input:not([type="hidden"]),select,textarea')]
                      .some(x=>x!==control && !x.closest('[role="listbox"]'))) break;
                  const lists=[...up.querySelectorAll('[role="listbox"]')].filter(el=>!el.contains(control));
                  if(lists.length===1) root=lists[0];
                  else if(lists.length>1) break;
                }
              }
              if(!root){
                // No name for its list: accept the nearest option container
                // that TOUCHES the control. A header menu matching the same
                // selectors is metres away and is not this control's popup.
                const cr=control.getBoundingClientRect();
                const near=NS.deepQueryAll(cfg.containers)
                  .filter(visible)
                  .filter(el=>{
                    if(el.contains(control)) return false;
                    // Another picker's chosen chips are not this list (Workday:
                    // Speaking read the Skills selectedItemList).
                    if(el.matches('[data-automation-id="selectedItemList"]') || el.closest('[data-automation-id="selectedItemList"]')) return false;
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
                viaProximity=true;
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
              const nodes=window.__EAA.innermost(pool);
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
              // A box that merely touches the control and holds no rows is
              // not proof the list is empty: Revolut's sheet was still
              // sliding in and the writer reported "no options".
              // A GROUPED LIST HIDES ITS ROWS UNTIL THE GROUP IS OPENED.
              // Sanofi's "How did you hear about us?" (Angular Material
              // multi-level select) showed 13 group titles and no options;
              // the rows were read as none and the field stopped the run.
              for(const row of NS.deepQueryWithin(root, '[role="group"] [role="option"]')){
                const text=clean(row.textContent);
                if(text && !out.includes(text) && out.length<400) out.push(text);
              }
              if(!out.length && viaProximity) return null;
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
                    '[role="option"],[role="menuitem"],[role="listbox"] li,[role="grid"] [role="gridcell"],'
                    +'[data-automation-id*="option"],[data-value],'
                    +'[class*="option" i],[id*="-select-row-" i],[class*="ListItem"],[class*="dropdown" i] li,'
                    +'[class*="menu" i] li,'
                    // Lever renders each city as <div class="dropdown-location">
                    // inside <div class="dropdown-results">; no li, no role,
                    // so every selector above missed the entire list.
                    +'[class*="dropdown-results" i] > *,[class*="dropdown-item" i],[class*="resultsItem" i],[class*="results__item" i],[class*="result-item" i],'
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
                  const nodes=window.__EAA.innermost(pool);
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

    def _safe_escape(self) -> None:
        """Press Escape only to close an OPEN list, never a modal form.

        askblue opens its application in a dialog; the dial and date paths
        pressed Escape "just in case", the dialog closed, every control
        "vanished from the DOM" and the run looped on Phone Number.
        """
        try:
            open_list = bool(self.page.evaluate(deep_script(r"""() => {
              const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
                return r.width > 2 && r.height > 2 && s.display !== 'none' && s.visibility !== 'hidden'; };
              const lists = [...window.__EAA.deepQueryAll('[role="listbox"],[role="menu"],.select2-dropdown,.chosen-drop,.selectize-dropdown,.iti__country-list,.flatpickr-calendar.open,.air-datepicker.-active-,[class*="dropdown-menu" i],[class*="__menu" i],[class*="popover" i]')].filter(vis);
              if (lists.length) return true;
              const exp = [...window.__EAA.deepQueryAll('[aria-expanded="true"]')].filter(vis);
              return exp.some(el => !el.closest('[role="dialog"],[aria-modal="true"],dialog') || el.matches('[role="combobox"],[aria-haspopup]'));
            }""")))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_safe_escape.probe")
            open_list = False
        if not open_list:
            return
        # INSIDE A MODAL, ESCAPE IS THE MODAL'S. Bending Spoons' degree editor
        # listens on the document: Escape closed the react-select menu AND the
        # editor, so no degree was ever added. There the list is closed the
        # way a person does it -- a click on the panel's own empty corner.
        try:
            spot = self.page.evaluate(deep_script(r"""() => {
              const S = window.__EAA.surface();
              if (!S) return null;
              let panel = S;
              const W = innerWidth, H = innerHeight;
              const ctl = S.querySelector('input:not([type=hidden]),select,textarea,[role=combobox]');
              if (ctl) { for (let n = ctl.parentElement; n && n !== S; n = n.parentElement) {
                const r = n.getBoundingClientRect(); if (r.width < W * 0.9 || r.height < H * 0.9) panel = n; } }
              const r = panel.getBoundingClientRect();
              // "Empty" is checked, not assumed: on Kyndryl that point was the
              // site menu's "Join Talent Community" and the form was gone.
              // a rounded corner is not the panel: the top middle comes first
              const spots = [[r.left + r.width / 2, r.top + Math.min(14, r.height / 4)]];
              for (const f of [0.2, 0.35, 0.5, 0.65, 0.8]) for (const x of [r.left + 5, r.right - 5, r.left + r.width / 2])
                spots.push([x, Math.max(4, Math.min(H - 4, r.top + r.height * f))]);
              for (const [x, y] of spots) {
                if (x < 2 || x > W - 2 || y < 2 || y > H - 2) continue;
                let hit = document.elementFromPoint(x, y);
                while (hit && hit.shadowRoot) { const deep = hit.shadowRoot.elementFromPoint(x, y); if (!deep || deep === hit) break; hit = deep; }
                if (!hit || !S.contains(hit) || hit === S) continue;
                if (hit.closest('a[href],button,[role=button],[role=link],[role=menuitem],[role=tab],[role=listbox],[role=option],input,select,textarea,label')) continue;
                return {x, y};
              }
              return {modal: true};
            }"""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_safe_escape.surface")
            spot = None
        if spot and spot.get("modal"):
            # No empty place on the window: the list only loses the focus.
            # Escape closed Workable's whole application (AmeriSave, 2026-12-27).
            try:
                self.page.evaluate("() => document.activeElement && document.activeElement.blur()")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_safe_escape.blur")
            return
        if spot:
            try:
                self.page.mouse.click(float(spot["x"]), float(spot["y"]))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_safe_escape.click")
            return
        try:
            self.page.keyboard.press("Escape")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_safe_escape")

    def _keys_reach(self, target) -> bool:
        """Will keystrokes land in this control (or the picker it opened)?

        The keyboard types into document.activeElement. A forced click that
        did not move focus left it on the previous box, and the search term
        went there instead (Kuehne+Nagel: Postal Code "34000ürkiye").
        """
        try:
            return bool(target.evaluate(r"""el => {
              const a = document.activeElement;
              if (!a || a === document.body) return true;
              if (a === el || el.contains(a)) return true;
              // ANOTHER QUESTION'S BOX FIRST. Microsoft's Country/region
              // combobox kept the focus; being a combobox it passed the test
              // below and the authorization "No" was typed into it.
              {
                const mine = el.getAttribute('data-eaa-field');
                const theirs = a.getAttribute('data-eaa-field');
                if (theirs && mine && theirs !== mine) return false;
              }
              if (a.closest('[role="listbox"],[role="dialog"],[role="combobox"],[class*="dropdown" i],[class*="select" i],[class*="picker" i],[class*="menu" i]')) return true;
              if (/^(input|textarea)$/i.test(a.tagName) || a.isContentEditable) {
                const mine = el.getAttribute('data-eaa-field');
                const theirs = a.getAttribute('data-eaa-field');
                // Another answer box of this form holds the focus.
                if (theirs && theirs !== mine) return false;
                if (a.getAttribute('role') === 'searchbox' || a.type === 'search') return true;
                return !theirs;
              }
              return true;
            }"""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_keys_reach")
            return False

    def _open_group_holding(self, answer: str) -> bool:
        """Expand the collapsed option group that holds this row.

        Multi-level selects (Angular Material optgroups, Sanofi) keep each
        group's rows hidden until its title is clicked; a hidden row cannot
        be clicked, so the title goes first. True when a group was opened.
        """
        try:
            marked = bool(eval_deep(
                self._scope,
                r"""
                (wanted) => {
                  const NS=window.__EAA;
                  const norm=v=>String(v||'').replace(/\s+/g,' ').trim().toLowerCase();
                  const w=norm(wanted);
                  document.querySelectorAll('[data-eaa-group-open]').forEach(e=>e.removeAttribute('data-eaa-group-open'));
                  for(const row of NS.deepQueryAll('[role="listbox"] [role="group"] [role="option"]')){
                    if(norm(row.textContent)!==w) continue;
                    const r=row.getBoundingClientRect();
                    if(r.width>0 && r.height>0) return false;
                    const group=row.closest('[role="group"]');
                    const id=group.getAttribute('aria-labelledby');
                    const title=(id && group.querySelector('[id="'+id+'"]')) || group.firstElementChild;
                    if(!title) return false;
                    title.setAttribute('data-eaa-group-open','1');
                    return true;
                  }
                  return false;
                }
                """,
                str(answer or ""),
                default=False,
            ))
            if not marked:
                return False
            self._scope.locator('[data-eaa-group-open="1"]').first.click(timeout=1500)
            self.page.wait_for_timeout(350)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_group_holding")
            return False

    def _click_visible_dropdown_choice(
        self,
        target: Locator,
        answer: str,
        aliases: list[str],
    ) -> bool:
        visible = self._visible_dropdown_option_texts(target)
        # A list shut by the preparation click (a focused react-select closes
        # on click) is opened again before deciding there is nothing to pick:
        # Bending Spoons' English level saw no rows and stopped four jobs.
        if not visible and target is not None and self._ensure_popup_open(target):
            visible = self._visible_dropdown_option_texts(target)
        if not visible and target is not None:
            # The toggle click shut a list that was open, and the control still
            # says expanded: the keyboard opens a react-select either way.
            try:
                if str(target.get_attribute("role") or "") == "combobox":
                    target.focus(timeout=800)
                    target.press("ArrowDown")
                    self.page.wait_for_timeout(300)
                    visible = self._visible_dropdown_option_texts(target)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_click_visible_dropdown_choice.arrow")
        if not visible:
            return False
        if self._open_group_holding(answer):
            visible = self._visible_dropdown_option_texts(target) or visible

        choice = find_option(answer, visible, threshold=0.68)
        if choice is None:
            for alias in aliases:
                choice = find_option(alias, visible, threshold=0.68)
                if choice is not None:
                    break
        if choice is None and not getattr(self, "_strict_record_write", False):
            # "Milan (Italy)" is the row "On-site (Milan)": the place the answer
            # names before its bracket, as a whole word in exactly one row.
            # Bending Spoons' work-location list fell to "On-site (London)".
            head = normalize_text(re.split(r"[(,]", str(answer or ""))[0])
            if len(head) >= 4:
                named = [row for row in visible if re.search(rf"\b{re.escape(head)}\b", normalize_text(row))]
                if len(named) == 1:
                    choice = named[0]
        if choice is not None and getattr(self, "_strict_record_write", False) and _says_less(answer, choice) and all(_says_less(a, choice) for a in aliases if a):
            choice = None
        if choice is None:
            return False

        try:
            marked = bool(eval_deep(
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
                  // The named element counts only if it is a list (Select2
                  // names its rendered value span; see _own_popup_option_texts).
                  const isList=el=>!!el && (el.matches('[role="listbox"],[role="menu"],[role="tree"],[role="grid"],ul,ol')
                    || !!el.querySelector('[role="option"],[role="menuitem"],[role="treeitem"],li'));
                  const owned=[control.getAttribute?.('aria-controls'), control.getAttribute?.('aria-owns')]
                    .filter(Boolean).flatMap(v=>String(v).split(/\s+/)).filter(Boolean)
                    .map(id=>NS.deepQueryAll('#'+(window.__eaaEsc||CSS.escape)(id))[0]||null)
                    .find(isList)||null;
                  const containers=NS.deepQueryAll(
                    '[role="listbox"],[role="menu"],[data-radix-popper-content-wrapper],'
                    +'[class*="popover" i],[class*="dropdown" i],[class*="select-menu" i],'
                    +'[class*="menu-list" i],[class*="autocomplete" i],[class*="places__results" i],[class*="suggestions" i],.pac-container'
                  ).filter(visible);
                  const cr=control.getBoundingClientRect();
                  containers.sort((a,b)=>{
                    const ar=a.getBoundingClientRect(), br=b.getBoundingClientRect();
                    const ad=Math.abs(ar.top-cr.bottom)+Math.abs(ar.left-cr.left);
                    const bd=Math.abs(br.top-cr.bottom)+Math.abs(br.left-cr.left);
                    return ad-bd;
                  });
                  const roots=owned&&visible(owned) ? [owned] : containers.slice(0,3);
                  const selectors='[role="option"],[role="menuitem"],[role="listbox"] li,[role="grid"] [role="gridcell"],'
                    +'[data-automation-id*="option"],[data-value],'
                    +'[class*="option" i],[id*="-select-row-" i],[class*="ListItem"],[class*="dropdown" i] li,[class*="menu" i] li,'
                    +'[class*="dropdown-results" i] > *,[class*="dropdown-item" i],[class*="resultsItem" i],[class*="results__item" i],[class*="result-item" i],'
                    +'[class*="dropdown-location" i],[class*="suggestion" i] li,'
                    +'[class*="typeahead" i] li,[class*="autocomplete" i] li,.pac-container .pac-item';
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
                  const nodes=window.__EAA.innermost(pool);
                  const w=norm(wanted);
                  // A PIECE OF A WORD IS NOT THE ROW. "Other" matched inside
                  // "Christian Brothers University" and that school was sent
                  // as the applicant's own (Lincoln, 2026-12-25).
                  const wordIn=(whole,piece)=>{
                    if(!piece) return false;
                    for(let at=whole.indexOf(piece);at>=0;at=whole.indexOf(piece,at+1)){
                      if(!at || !/[a-z0-9]/.test(piece[0]) || !/[a-z0-9]/.test(whole[at-1])) return true;
                    }
                    return false;
                  };
                  const scored=nodes.map(el=>{
                    const t=norm(NS.rowText(el, 200));
                    let score=0;
                    if(t===w) score=100;
                    else if(t.startsWith(w+' ')||t.endsWith(' '+w)) score=90;
                    else if(wordIn(t,w)||wordIn(w,t)) score=75;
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
                  // MARK THE ROW; PYTHON CLICKS IT WITH A REAL POINTER.
                  //
                  // el.click() is a DOM method call, not a pointer sequence.
                  // Lucca's <lu-select-option> ignores it completely: measured
                  // live, the right row was "clicked" and the box stayed
                  // EMPTY, so every strategy after it typed spellings at a
                  // list that had already been offered the answer.
                  // Through shadow roots: a mark left on the previous widget's
                  // row (SmartRecruiters spl rows sit in shadow DOM) was
                  // .first and got the click -- each list's answer toggled
                  // the previous list's chip off (Kanz, 2026-12-21).
                  NS.deepQueryAll('[data-eaa-option-target]')
                    .forEach(el=>el.removeAttribute('data-eaa-option-target'));
                  picked.setAttribute('data-eaa-option-target','1');
                  try{ picked.scrollIntoView({block:'nearest'}); }catch(_){}
                  return true;
                }
                """,
                choice,
                default=False,
            ))
        except Exception:
            return False
        if not marked:
            return False
        return self._click_marked_option_row()

    def _visible_point_of(self, row: Locator) -> tuple[float, float] | None:
        """Where this row can actually be clicked, inside every clipper.

        A LONG ROW STICKS OUT OF ITS OWN PANEL. Lucca's dial rows are 302px
        wide inside a 202px popup and the list scrolls: measured live, the row
        for "Türkiye (+90)" reported y=716 while the panel ended at y=688, so
        Playwright's click -- which does not account for ancestor clipping --
        landed on the transparent backdrop behind it. The panel closed, nothing
        was selected, and the engine went back to typing spellings.
        """
        try:
            box = row.evaluate(
                r"""el => {
                  try { el.scrollIntoView({block:'nearest', inline:'nearest'}); } catch (_) {}
                  const r = el.getBoundingClientRect();
                  let x0=r.left, y0=r.top, x1=r.right, y1=r.bottom;
                  for (let n=el.parentElement; n; n=n.parentElement) {
                    const s = getComputedStyle(n);
                    const clips = /(auto|scroll|hidden|clip)/.test(
                      String(s.overflow)+String(s.overflowX)+String(s.overflowY)
                    );
                    if (!clips) continue;
                    const p = n.getBoundingClientRect();
                    x0=Math.max(x0,p.left); y0=Math.max(y0,p.top);
                    x1=Math.min(x1,p.right); y1=Math.min(y1,p.bottom);
                  }
                  const vw=window.innerWidth, vh=window.innerHeight;
                  x0=Math.max(x0,0); y0=Math.max(y0,0);
                  x1=Math.min(x1,vw); y1=Math.min(y1,vh);
                  if (x1-x0 < 3 || y1-y0 < 3) return null;
                  return {x:(x0+x1)/2, y:(y0+y1)/2, left:r.left, top:r.top};
                }"""
            , timeout=1500)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_visible_point_of")
            return None
        if not isinstance(box, dict):
            return None
        try:
            x, y = float(box["x"]), float(box["y"])
        except Exception:  # noqa: BLE001
            return None
        # THE POINT IS IN THE ROW'S OWN FRAME; THE MOUSE IS IN THE PAGE'S.
        #
        # getBoundingClientRect answers inside the document that holds the
        # row, and page.mouse clicks in the top-level viewport. On a form in an
        # iframe -- Exness embeds its Greenhouse board -- every row click landed
        # the iframe's offset away from the row and still reported success:
        # "Istanbul, Turkey" was on screen, "clicked" six times, never chosen.
        # Playwright's bounding_box is in page coordinates, so the difference
        # between the two boxes is the frame's offset (zero on the main frame).
        try:
            page_box = row.bounding_box(timeout=1_000)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_visible_point_of.bounding_box")
            page_box = None
        if page_box is None:
            return None
        try:
            x += float(page_box["x"]) - float(box["left"])
            y += float(page_box["y"]) - float(box["top"])
        except Exception:  # noqa: BLE001
            return None
        return x, y

    def _commit_option_by_keyboard(self, target: Locator, wanted: str) -> bool:
        """Walk the widget's own active row to ``wanted`` and press Enter.

        A control with ``aria-activedescendant`` is telling us how it is
        operated: the rows are not buttons, they are entries the input walks
        over. Lucca's prefix picker is one -- a real mouse click on the row
        closed the panel and selected NOTHING, three times in a row on the live
        form, while ArrowDown to "Türkiye (+90)" plus Enter committed it.
        """
        try:
            if not target.get_attribute("aria-activedescendant"):
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_commit_option_by_keyboard.probe")
            return False
        wanted_norm = normalize_text(wanted)
        if not wanted_norm:
            return False

        def active_text() -> str:
            try:
                return str(target.evaluate(
                    r"""el => {
                      const id=el.getAttribute('aria-activedescendant')||'';
                      const node=id?document.getElementById(id):null;
                      return node
                        ? String(node.innerText||node.textContent||'')
                            .replace(/\s+/g,' ').trim()
                        : '';
                    }"""
                ) or "")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_commit_option_by_keyboard.active")
                return ""

        seen: set[str] = set()
        for _ in range(self.KEYBOARD_ROW_WALK_LIMIT):
            self._check_cancelled()
            current = active_text()
            normalized = normalize_text(current)
            if normalized and (
                normalized == wanted_norm
                or wanted_norm in normalized
                or normalized in wanted_norm
            ):
                try:
                    target.press("Enter", timeout=1_200)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_commit_option_by_keyboard.enter")
                    return False
                self.page.wait_for_timeout(300)
                print(f"      [KLAVYE] satır seçildi: {current[:40]}")
                return True
            if normalized in seen:
                return False
            if normalized:
                seen.add(normalized)
            try:
                target.press("ArrowDown", timeout=1_200)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_commit_option_by_keyboard.arrow")
                return False
            self.page.wait_for_timeout(90)
        return False

    def _click_marked_option_row(self) -> bool:
        """Click the row the option scan marked, with a real pointer.

        Playwright's click is a genuine mouse sequence through CDP; a widget
        that listens for pointerdown/mouseup (Angular Material, Lucca's
        lu-select) never hears ``el.click()``. The synthetic call stays as the
        fallback for a row the mouse cannot reach -- offscreen, covered, or
        inside a container that scrolls under the cursor.
        """
        row = self._scope.locator('[data-eaa-option-target="1"]').first
        try:
            if not row.count():
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_click_marked_option_row.count")
            return False
        clicked = False
        point = self._visible_point_of(row)
        # A SHEET THAT IS STILL SLIDING IN MOVES ITS ROWS UNDER THE CURSOR.
        # Revolut's bottom-sheet list was clicked mid-animation: the pointer
        # landed on the backdrop, the sheet closed, nothing was chosen, twice.
        for _ in range(8):
            if point is None:
                break
            self.page.wait_for_timeout(70)
            settled = self._visible_point_of(row)
            if settled is not None and abs(settled[0] - point[0]) < 1 and abs(settled[1] - point[1]) < 1:
                break
            point = settled
        if point is not None:
            try:
                self.page.mouse.click(point[0], point[1])
                clicked = True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_click_marked_option_row.point")
        if clicked:
            # The caller polls for the widget's own answer.
            self.page.wait_for_timeout(40)
            return True
        try:
            # A row with no box of its own (SmartRecruiters' spl-select-option
            # is display:contents, drawn in its shadow root) never becomes
            # "visible": the wait cost 2 s on every list (2026-12-12).
            row.click(timeout=2_000 if row.is_visible() else 1)
            clicked = True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_click_marked_option_row.pointer")
            try:
                row.evaluate(
                    "el => { el.click(); el.dispatchEvent("
                    "new MouseEvent('click',{bubbles:true,cancelable:true,view:window})); }"
                )
                clicked = True
            except Exception as _obs_exc2:  # noqa: BLE001
                obs.swallowed(_obs_exc2, "_click_marked_option_row.synthetic")
        try:
            # A list that closed took the row with it: waiting for it cost 1 s a pick (Meta).
            if row.count():
                row.evaluate("el => el.removeAttribute('data-eaa-option-target')", timeout=300)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_click_marked_option_row.unmark")
        return clicked

    def _dropdown_choice_committed(self, target: Locator, expected: str) -> bool:
        """Verify framework state, not merely that an option received a click."""
        if self._dropdown_state_committed(target, expected):
            if getattr(self, "_strict_record_write", False):
                # "Assistant" is a whole word of the job title, not the title.
                try:
                    shown = str(target.evaluate("n => n.value || n.innerText || ''") or "")
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_dropdown_choice_committed.strict")
                    shown = ""
                if shown.strip() and _says_less(expected, shown):
                    return False
            return True
        # The widget's host may hold the answer as a row id (spl-autocomplete).
        try:
            held = list(target.evaluate(self._HOST_OPTION_VALUES_JS) or [])
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_dropdown_choice_committed.host")
            held = []
        if held and normalize_text(expected) in {normalize_text(v) for v in held}:
            try:
                target.evaluate(
                    "(n, v) => n.setAttribute('data-eaa-selection-receipt', v)", held[0]
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_dropdown_choice_committed.receipt")
            return True
        return False

    def _dropdown_state_committed(self, target: Locator, expected: str) -> bool:
        try:
            return bool(target.evaluate(
                r"""
                (node, wanted) => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD')
                    .replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const w=norm(wanted);
                  // A Radix trigger that still says data-placeholder chose
                  // nothing, whatever its hidden <select> holds (onlyfy).
                  if(node.hasAttribute?.('data-placeholder') && node.getAttribute?.('role')==='combobox') return false;
                  const clicked=clean(node.getAttribute?.('data-eaa-option-click-receipt')||'');
                  const wantedValues=[w,norm(clicked)].filter(Boolean);
                  // A part matches only as whole words. "linkedinlinkedin" --
                  // the answer typed twice into SuccessFactors' picklist, which
                  // then said "Keine Ergebnisse" -- contains "linkedin" and was
                  // accepted as the selection; so would a typed "link".
                  const within=(whole,part)=>{
                    const at=whole.indexOf(part);
                    if(at<0) return false;
                    const before=whole.charAt(at-1), after=whole.charAt(at+part.length);
                    return !/[a-z0-9]/.test(before) && !/[a-z0-9]/.test(after);
                  };
                  const matches=v=>wantedValues.some(candidate=>
                    v===candidate || (candidate.length>=4 && (within(v,candidate)||within(candidate,v)))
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
                  // A RECEIPT IS NOT CONSUMED BY READING IT.
                  //
                  // `accept` trades the click receipt for a selection receipt.
                  // SuccessFactors' picklist keeps its list open and names no
                  // aria-selected row, so the second check of the same commit
                  // found nothing left to prove it, said "not committed", and
                  // the typing path wrote "Social" over "Social Media".
                  const receipt=norm(node.getAttribute?.('data-eaa-selection-receipt')||'');
                  // A Places box retyped to "Istanbul" after the pick of
                  // "Istanbul, İstanbul" has lost the place: only the exact
                  // picked text still proves it.
                  const placesBox=Boolean(node.classList?.contains('pac-target-input'));
                  if(!clicked && receipt && nowValue && matches(nowValue)
                     && (nowValue===receipt || (!placesBox && (receipt.includes(nowValue) || nowValue.includes(receipt))))) return true;
                  const role=norm(node.getAttribute?.('role'));
                  // A box inside a places/suggestion widget is a search box too,
                  // ARIA or not: cezanneHR's <div class="googlePlaces"><input>
                  // took its own typed "Istanbul" as the chosen place and the
                  // site kept saying "Location is required" (x3, 2026-11-06).
                  const autocomplete=Boolean(node.getAttribute?.('aria-autocomplete'))
                    || role==='combobox' || Boolean(node.getAttribute?.('aria-haspopup'))
                    // Google adds pac-target-input to every Places box itself;
                    // cezanne's wrapper lost its "googlePlaces" class
                    // (now <div google-places-input>) and typed text passed.
                    || Boolean(node.classList?.contains('pac-target-input'))
                    || !!node.closest?.('[google-places-input],[class*="places" i],[class*="autocomplete" i],[class*="typeahead" i],[class*="suggest" i],[class*="geosuggest" i]');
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
                  // Select2/Chosen commit into the hidden native <select> they
                  // mirror; the visible box is a rendering of it.
                  const mirror=(el=>{const hidden=s=>{const cs=getComputedStyle(s),r=s.getBoundingClientRect();return cs.display==='none'||cs.visibility==='hidden'||r.width<3||r.height<3||/select2-hidden-accessible|bs-select-hidden/.test(s.className||'');};const known=el?.closest?.('.select2-container,.chosen-container,.dselect-wrapper,.bootstrap-select,.nice-select,.ts-wrapper,.selectize-control,.choices');const host=known||el?.parentElement;if(!host)return null;const r=host.querySelector?.('[id^="select2-"][id$="-container"]');const byId=r?document.getElementById(r.id.replace(/^select2-/,'').replace(/-container$/,'')):null;if(byId?.tagName==='SELECT')return byId;if(/_chosen$/.test(host.id||'')){const c=document.getElementById(host.id.replace(/_chosen$/,''));if(c?.tagName==='SELECT')return c;}const inner=host.querySelector?.('select');if(inner&&inner!==el&&hidden(inner))return inner;let p=host.previousElementSibling;for(let i=0;p&&i<3;i++,p=p.previousElementSibling){if(p.tagName==='SELECT'&&(known||hidden(p)))return p;}const cell=host.parentElement;const marked=cell?[...cell.querySelectorAll('select[data-eaa-aux-select="surrogate-backed"]')]:[];return marked.length===1?marked[0]:null;})(node);
                  if(mirror && clean(mirror.value)){
                    const raw=clean(mirror.selectedOptions?.[0]?.text||'');
                    if(raw && matches(norm(raw))) return accept(raw);
                  }
                  // A WEB COMPONENT'S CHIP IS ITS COMMIT. SmartRecruiters'
                  // <spl-multiselect-autocomplete> draws "LinkedIn" as
                  // spl-tag > .c-spl-tag-label two shadow roots down; unseen,
                  // the next strategy clicked the row again and removed it.
                  {
                    const chipHost=node.getRootNode?.()?.host;
                    if(chipHost && String(chipHost.tagName||'').includes('-')){
                      let hit='';
                      const walk=(root,depth)=>{
                        if(!root || depth>6 || hit) return;
                        for(const el of root.querySelectorAll('*')){
                          if(/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(el.className||''))){
                            const t=clean(el.textContent||'');
                            if(t && matches(norm(t))){ hit=t; return; }
                          }
                          if(el.shadowRoot) walk(el.shadowRoot, depth+1);
                        }
                      };
                      walk(chipHost.shadowRoot,0);
                      if(hit) return accept(hit);
                    }
                  }
                  const values=[
                    autocomplete ? '' : node.value,node.getAttribute?.('aria-valuetext'),
                    node.getAttribute?.('data-value'),node.getAttribute?.('data-selected-value')
                  ].map(norm).filter(Boolean);
                  if(values.some(matches)) return accept(clicked||wanted);
                  // A BUTTON-SHAPED SELECT SHOWS ITS CHOICE AS ITS OWN TEXT.
                  // BambooHR (Fabric) keeps the hidden <select>'s option text
                  // empty and writes "Turkey" into the button (aria-label
                  // "Country Turkey"): the committed row was read as a failure
                  // and the next strategy picked Rwanda.
                  if(node.tagName==='BUTTON' || role==='button'){
                    const own=norm(node.innerText||node.textContent);
                    if(own && own!==norm(before) && matches(own)) return accept(clicked||wanted);
                    if(own && !clicked && matches(own)) return accept(wanted);
                  }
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
                      +'[class*="singleValue" i],.ng-value-label,[class*="single-value" i],[class*="selected-value" i]'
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
                  )].filter(el=>visible(el)&&el!==node
                    // Microsoft's own Country/region combobox ("Select a
                    // country") was taken as every list's search box and the
                    // next answer was typed into it (2026-10-28).
                    && !(el.getAttribute('data-eaa-field') && el.getAttribute('data-eaa-field')!==node.getAttribute('data-eaa-field')));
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
        if exact_choice and getattr(self, "_strict_record_write", False) and _says_less(answer, exact_choice):
            # A RECORD ROW IS NOT SPELLED BY A ROW THAT SAYS LESS. The first
            # nine rows of Revolut's lists turned "Computer Engineering" into
            # "Aerospace Engineering" and "System & Network Assistant
            # Specialist" into "Assistant", and only that row was searched.
            exact_choice = None
        if exact_choice:
            # THE LIST ALREADY SAID HOW IT SPELLS THE ANSWER. Its rows were
            # read ("Yes", "No"), so "Ja", "Oui", "Sí", "Si" can only filter it
            # to "No results found" -- typed one after another into a Select2
            # search box on a form that offered "Yes". Only the row's own text
            # is typed; aliases stay for a list nobody could read.
            aliases = [exact_choice]
        if phone_dial:
            # THE DIGITS ARE WHAT A DIAL FILTER MATCHES.
            #
            # The row's own name is what a RENDERED list matches, and it stays
            # in the list below for the click. But Lucca's picker answers
            # "Türkiye (+90)" with "We couldn't find any results" and answers
            # "90" with the row itself, so the digits are typed first -- as the
            # applicant does by hand.
            aliases = [applicant.dial(), applicant.dial_code(), *aliases, *applicant.phone_country().spellings[:3]]
        # Stable unique order.
        terms: list[str] = []
        for item in aliases:
            if item and item not in terms:
                terms.append(item)
        terms = terms[:12]
        # A row named "Other – not listed" is found by its head word: the
        # whole string with its dash filtered Revolut's search to nothing.
        for item in list(terms):
            head = re.split(r"\s+[–—-]\s+|:\s+|,\s+|\s+\(", str(item), maxsplit=1)[0].strip()
            if len(head) >= 3 and head != item and head not in terms:
                terms.append(head)
        # A SCHOOL IS LISTED IN ITS OWN LANGUAGE. Infosys answers "Anadolu
        # University" with "No results found" and "Anadolu" with "Anadolu
        # Üniversitesi" (2026-12-12). The row is still picked by the full name.
        school = re.fullmatch(r"(?i)\s*(.{4,60}?)\s+(?:university|üniversitesi|universitesi)\s*", str(answer or ""))
        if school and school.group(1) not in terms:
            terms.append(school.group(1))

        # THE LIST THE OPTION READ LEFT OPEN IS ANSWERED AS IT IS.
        # Clicking an open picker closes it (react-select, MUI): the row read a
        # moment ago would then be gone, and every strategy below reopens it.
        left_open = (
            getattr(self, "_discovery_open_key", "")
            and self._popup_expanded_state(target) == "true"
        )
        self._discovery_open_key = ""
        # "Open" must still mean "a row can be clicked". Red Bull's cosmos
        # list said aria-expanded="true" after something else took the focus,
        # the row click landed on the control, and five more strategies ran
        # (6.6 s) and left the list open over the next question.
        if left_open and not self._owned_row_hittable(target):
            self._safe_escape()
            left_open = False
        if not left_open:
            try:
                clear_of_cover(target)
                target.click(force=True, timeout=1200)
            except Exception:
                try:
                    target.press("Space")
                except Exception:
                    return False
            self.page.wait_for_timeout(55)
        self._await_owned_popup_rows(target)
        # A box that does not open on a click opens from its own arrow
        # (UI5 value-help on SuccessFactors). Without this the list was only
        # reached by the fourth strategy, after the page's own menu had been
        # read as the options.
        if not left_open and not self._own_popup_option_texts(target):
            if self._open_own_dropdown_toggle(target):
                import time as _time
                deadline = _time.monotonic() + 2.5
                while _time.monotonic() < deadline and not self._own_popup_option_texts(target):
                    self.page.wait_for_timeout(150)

        # 0) It may already be visible after opening; resolve semantically using
        # Python's find_option (localized bool/gender/level/country aware).
        if self._click_visible_dropdown_choice(target, answer, terms):
            # A CLICKED ROW IS READ WHEN THE WIDGET HAS ANSWERED.
            # 70ms was not enough on Lucca's picker: the check said no,
            # the next strategy clicked the same row again, and the
            # second click TOGGLED the selection back off.
            if self._await_dropdown_commit(target, answer):
                return True
            if self._commit_option_by_keyboard(target, answer) and (
                self._await_dropdown_commit(target, answer)
            ):
                return True
            # THE WIDGET WROTE A DIFFERENT ROW THAN THE ONE CLICKED.
            #
            # SuccessFactors' paginated picklist, opened a second time (the
            # option scan opens it first), maps a click on row k to row k-1:
            # measured live, the pointer on "LinkedIn" committed "Instagram",
            # every time, whether the scan had closed it with Escape, Tab, a
            # click outside or a second click. Once any row is committed the
            # list is aligned again, and the same click lands. The typing path
            # that used to follow wrote "LinkedInLinkedIn" over it.
            wrong = self._other_row_committed(target, answer, known_options)
            if wrong:
                print(
                    f"      [DROPDOWN] {answer[:40]}: widget '{wrong[:40]}' satırını "
                    "yazdı; liste yeniden açılıp aynı satır bir kez daha tıklanıyor"
                )
                obs.event(
                    "dropdown.other_row_committed", level="WARNING",
                    answer=str(answer)[:80], committed=wrong[:80],
                )
                try:
                    clear_of_cover(target)
                    target.click(force=True, timeout=1200)
                    self.page.wait_for_timeout(55)
                    self._await_owned_popup_rows(target)
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_select_virtualized_dropdown.reopen")
                if self._click_visible_dropdown_choice(target, answer, terms) and (
                    self._await_dropdown_commit(target, answer)
                ):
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
                self._check_field_clock()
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

                # THE LIST FILTERS AFTER THE KEYSTROKE, NOT WITH IT. Vuetify's
                # autocomplete (Skeeled Country) still showed its 54 unfiltered
                # rows 55 ms after "Turkey" and the filtered one ~0.3 s later;
                # read at once, the row was "missing" and the next strategies
                # piled "TurkeyTurkey" into the box.
                if str(state.get("type") or "") not in {"number", "tel"}:
                    rows = self._wait_for_real_dropdown_options(1500, target, candidate)
                    if self._list_ignored_term(rows, candidate):
                        self._refocus_and_retype(target, candidate)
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

        # 2) Searchable popup: type candidate terms into the popup's own (focused) search box, else the nearest one.
        search = None
        # A BUTTON THAT OPENS ITS OWN SEARCH. Revolut's university list
        # is an input[type=button]; the search box exists only once it is
        # open and takes the focus, so the nearest-box read found nothing
        # and "Other – not listed" was never typed for.
        try:
            button_like = bool(target.evaluate(
                "el => el.matches('button,input[type=button],[role=button]')"
                " && el.getAttribute('aria-haspopup') === 'listbox'"
            ))
            if button_like:
                typing_box = (
                    "el => el.matches('input:not([type=button]):not([type=submit])"
                    ":not([type=checkbox]):not([type=radio])')"
                )

                mine = str(target.get_attribute("data-eaa-field") or "")

                def focused_search():
                    focused = self.page.locator(":focus").first
                    if not (focused.count() and focused.evaluate(typing_box)):
                        return None
                    # Microsoft: the focus still sat in Country/region, and
                    # "No" for the next question was typed into it as its
                    # search (2026-10-28). Another question's box is no search.
                    theirs = str(focused.get_attribute("data-eaa-field") or "")
                    return None if theirs and mine and theirs != mine else focused

                # An open popup already holds the focus; clicking the button
                # again would close it (its aria-expanded stays "false").
                search = focused_search()
                for _attempt in range(2):
                    if search is not None:
                        break
                    target.click(timeout=1500)
                    for _ in range(8):
                        self.page.wait_for_timeout(120)
                        search = focused_search()
                        if search is not None:
                            break
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_select_virtualized_dropdown.popup_search")
        if search is None:
            search = self._nearest_dropdown_search_input(target)
        if search is not None:
            for term in terms[:8]:
                self._check_field_clock()
                self._check_cancelled()
                # KEYSTROKES, THEN THE SERVER'S ANSWER. select2 searches on
                # keyup: fill() changed the box and the list stayed on its
                # first 51 cities (between.tech), and the ajax rows arrive
                # ~1 s after the last key -- read after 55 ms, "Istanbul" was
                # declared missing from a list that had it one search away.
                try:
                    search.fill("", timeout=650)
                    search.press_sequentially(term, delay=25, timeout=4000)
                except Exception:
                    try:
                        search.fill(term, timeout=650)
                    except Exception:
                        continue
                self._wait_for_real_dropdown_options(2400, target, term)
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
            self._check_field_clock()
            self._check_cancelled()
            try:
                clear_of_cover(target)
                target.click(force=True, timeout=700)
                if editable:
                    # Typeahead into a box that still holds the last term
                    # concatenates ("TurkeyTurkey"): the widget's own search
                    # then answers nothing, for every strategy after this one.
                    target.fill("", timeout=650)
                if not self._keys_reach(target):
                    # Keys go to the FOCUSED element. Kuehne+Nagel's "Country
                    # Code" select did not take focus from a forced click and
                    # "Türkiye" was typed into Postal Code ("34000ürkiye").
                    continue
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
                self._safe_escape()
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
            self._check_field_clock()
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
            self._safe_escape()
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_select_virtualized_dropdown")
        return False
