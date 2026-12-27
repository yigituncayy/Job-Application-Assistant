"""Answer controls that take several options: one chip per answer.

A multi-select is not a combobox answered repeatedly. Its receipt is the list
of chips beside the input, and its hazards are its own:

* The combobox path wrote ONE option and its verifier accepted any one match,
  so Greenhouse IONOS "Please select all of your tools and competencies" ended
  with one chip, "Operating systems", reported as answered.
* Backspace/Delete in an EMPTY react-select box removes the last chip
  (`backspaceRemovesValue`). The single-choice typing path clears with
  Ctrl+A, Delete, so it can never be used to add a second answer.
* A focused react-select toggles on click: the click after a commit closes
  the menu it should open (measured on Greenhouse); ArrowDown opens it.
* A row that is already chosen toggles off when clicked again, so the chips
  are read before every click and a present answer is never clicked.
* react-select hides chosen rows from its menu; "not in the list" after a
  commit is expected, not a failure.

Order per answer: chips -> list row (fresh open) -> type to reach the row
(Enter where the widget searches on Enter) -> the chip proves it. The field is
done only when EVERY answer is a chip.
"""
from __future__ import annotations

from app import applicant

import re
import time

from .... import obs
from ..ai.form_agent_v2 import classify_intent
from ..ai.option_matching import _is_job_location_preference
from ..ai.policy_location import plural_location_value
from ..ai.skill_checklist import engagement_list_value, skill_checklist_value
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from ..utils import split_multi_answer
from playwright.sync_api import Locator
from .constants import FormEngineConstants


# Same list as js/extract_fields.js multiSelectFor. Workday draws single
# prompts (Country Phone Code, source) with the same multiselect markup, so only
# its field id says multi there.
MULTI_SELECT_JS = r"""
node => {
  if (!node) return false;
  const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
  if (node.tagName === 'SELECT') return Boolean(node.multiple);
  if (node.getAttribute('aria-multiselectable') === 'true') return true;
  if (/\bmulti-?select\b/i.test(node.getAttribute('aria-label') || '')) return true;
  const owned = clean(`${node.getAttribute('aria-controls') || ''} ${node.getAttribute('aria-owns') || ''}`)
    .split(' ').filter(Boolean).map(id => document.getElementById(id)).filter(Boolean);
  if (owned.some(el => el.getAttribute('aria-multiselectable') === 'true')) return true;
  for (let n = node, i = 0; n && i < 12; i++) {
    if (/^spl-multiselect/i.test(String(n.tagName || ''))) return true;
    n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
  }
  try {
    return Boolean(node.closest(
      '[class*="value-container--is-multi"],[class*="ValueContainer--is-multi"],'
      + '[data-automation-id="formField-skills"],.ant-select-multiple,'
      + '.select2-selection--multiple,.select2-container--multiple,.chosen-container-multi,'
      + '.selectize-control.multi,.ts-wrapper.multi,[data-type="select-multiple"],'
      + '.MuiAutocomplete-root:has(.MuiAutocomplete-tag),.v-select--chips,.v-select--multiple'
      + ',[class*="multi-select-selected-options" i]'
    ));
  } catch (_) { return false; }
}
"""

# The chips of THIS control only: the walk stops before an ancestor that holds
# another control, so a neighbour's chip is never read as this answer.
_CHIPS_JS = r"""
node => {
  const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
  if (node.tagName === 'SELECT') {
    return [...(node.selectedOptions || [])].map(o => clean(o.text)).filter(Boolean);
  }
  // EVERY ADDED TAG IS A BOX OF ITS OWN (Revolut People's links): Enter in the
  // "new" box draws another input beside it. Unread, one link was added six times.
  const hint = clean(node.getAttribute('placeholder'));
  if (node.tagName === 'INPUT' && !clean(node.value) && /\benter\b/i.test(hint)) {
    let list = node.parentElement;
    for (let d = 0; list && d < 7; d++, list = list.parentElement) {
      const rows = [...list.querySelectorAll('input')].filter(el => el !== node && clean(el.getAttribute('placeholder')) === hint);
      if (rows.length) return rows.map(el => clean(el.value)).filter(Boolean);
      if (list.querySelectorAll('input:not([type="hidden"]),select,textarea').length > 1) break;
    }
  }
  // SmartRecruiters <spl-multiselect-autocomplete>: chips are spl-tag >
  // .c-spl-tag-label in shadow roots, seven hosts above the search box. Unread,
  // every committed row was reported "eklenemedi" (Kanz, 2026-12-21).
  for (let n = node, i = 0; n && i < 12; i++) {
    if (/^spl-multiselect/i.test(String(n.tagName || ''))) {
      const chips = [];
      const walk = (r, d) => { if (!r || d > 6) return; for (const c of r.querySelectorAll('*')) {
        if (/(^|[\s_-])(tag|chip|pill)-label\b/i.test(String(c.className || ''))) { const t = clean(c.textContent); if (t && !chips.includes(t)) chips.push(t); }
        if (c.shadowRoot) walk(c.shadowRoot, d + 1); } };
      walk(n.shadowRoot, 0);
      return chips;
    }
    n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
  }
  // A BUTTON-INPUT THAT WRITES ITS CHOICES AS TEXT. Revolut's locations
  // picker shows "Lisbon, Madrid, ..." (or "Consider me for all available
  // locations") as its value and draws no chips; unread, every ticked row was
  // clicked again and un-ticked.
  if (node.tagName === 'INPUT' && /^(button|text)$/i.test(node.type || '') && node.getAttribute('aria-haspopup')) {
    const v = clean(node.value);
    if (/\b(all available|all locations|alle standorte|todas las|toutes les)\b/i.test(v)) return ['__ALL__'];
    if (v && v.includes(',')) return v.split(',').map(clean).filter(Boolean);
    // ONE choice has no comma (Revolut shows "Dubai"): read as none, the
    // engine pressed the same row again and un-ticked it, location by location.
    const blank = /^(select|choose|please|seç|wähl|sélection|selecciona)/i;
    if (v && v.length < 80 && !blank.test(v)) return [v];
  }
  // bootstrap-select draws no chips: its button names the <select> it paints
  // (data-id) and that select holds the answer. Unread, a ticked "B2" was
  // reported missing and the next click un-ticked it (between.tech).
  {
    const id = node.getAttribute('data-id');
    const byId = id ? document.getElementById(id) : null;
    const backing = byId && byId.tagName === 'SELECT' ? byId
      : node.closest('.bootstrap-select')?.querySelector('select');
    if (backing && backing.multiple) {
      return [...backing.selectedOptions].map(o => clean(o.text)).filter(Boolean);
    }
    // select2: the search box sits in a container drawn right after its
    // <select>, and its chips are li[role=option] (R&S Nationality: a chosen
    // "TR - Turkish" read as no selection).
    // Gravity UI g-select (Nebius): no chips, the button reads
    // "Turkish, English, German"; each row was reported missing.
    const gs = node.closest('.g-select');
    if (gs) {
      const shown = clean(node.textContent || '');
      return shown ? shown.split(/\s*,\s*/).filter(Boolean) : [];
    }
    const s2 = node.closest('.select2-container');
    const s2back = s2 && s2.previousElementSibling;
    if (s2back && s2back.tagName === 'SELECT' && s2back.multiple) {
      return [...s2back.selectedOptions].map(o => clean(o.text)).filter(Boolean);
    }
  }
  // A TRIGGER THAT ONLY COUNTS ("1 item selected"). Amazon's Stencil select
  // names its listbox with aria-controls; open, the rows say aria-selected,
  // shut, the list is empty and a hidden input holds the value codes. Unread,
  // a chosen country was reported missing and clicked again (2026-12-21).
  {
    const listId = node.getAttribute && node.getAttribute('aria-controls');
    const list = listId ? document.getElementById(listId) : null;
    if (list && list.getAttribute('aria-multiselectable') === 'true') {
      const rows = [...list.querySelectorAll('[role="option"]')];
      if (rows.length) {
        return rows.filter(r => r.getAttribute('aria-selected') === 'true' || r.getAttribute('aria-checked') === 'true')
          .map(r => clean(r.innerText || r.textContent)).filter(Boolean);
      }
      const hidden = node.parentElement && node.parentElement.querySelector('input[type="hidden"][aria-controls="' + listId + '"], input[type="hidden"][data-test-component*="Hidden"]');
      if (hidden && hidden.value) return hidden.value.split(',').map(clean).filter(Boolean);
    }
  }
  const LABELS = '[class*="multi-value__label" i],[class*="multiValue__label" i],'
    + '[class*="MultiValueLabel" i],[data-automation-id="selectedItem"],'
    + '.MuiChip-label,.ant-select-selection-item-content,.select2-selection__choice__display,'
    + '.search-choice > span,.choices__list--multiple .choices__item,.ts-control > .item,'
    + '.selectize-input > .item,.v-chip__content,'
    // Microsoft careers pills: <div class=...multi-select-pill><span class=...label>.
    + '[class*="multi-select-pill" i] [class*="label" i],[class*="multi-select-pill__value-text" i],'
    // Vuetify v-select multiple without chips: "A1, A2" as plain spans.
    + '.v-select__selection-text,.v-autocomplete__selection-text,.v-combobox__selection-text,'
    // react-tagsinput / bootstrap-tagsinput / tagify: the box itself matches
    // [class*=tag] below and would read as ONE chip holding every tag.
    + '.react-tagsinput-tag,.bootstrap-tagsinput .tag,tag.tagify__tag,'
    // Tally: pills without a remove button.
    + '[class*="selected-option-pill" i],'
    // Material (Google Careers) chip grid: row > [label cell][remove cell];
    // the remove cell's tooltip says "Remove" and is not a chip.
    + '[role="grid"] [role="row"] > [role="gridcell"]:first-child';
  const CHIPS = '[class*="multi-value" i],[class*="multiValue" i],.select2-selection__choice,'
    + '[class*="chip" i],[class*="pill" i],[class*="token" i],[class*="tag" i]';
  const REMOVE = 'button,[role="button"],[aria-label*="remove" i],[aria-label*="delete" i],'
    + '[class*="remove" i],[class*="delete" i],svg';
  const chipText = el => {
    const copy = el.cloneNode(true);
    copy.querySelectorAll(REMOVE).forEach(x => x.remove());
    return clean(copy.innerText || copy.textContent || '').replace(/\s*,\s*$/, '');
  };
  const others = owner => [...owner.querySelectorAll('input:not([type="hidden"]),select,textarea')]
    .filter(el => el !== node).length;
  let owner = node.parentElement;
  let found = [];
  for (let depth = 0; owner && depth < 7; depth++, owner = owner.parentElement) {
    if (depth > 0 && others(owner)) break;
    let rows = [...owner.querySelectorAll(LABELS)].filter(el => !el.closest('[role="option"]'));
    if (!rows.length) {
      rows = [...owner.querySelectorAll(CHIPS)].filter(el =>
        !el.closest('[role="option"],[role="listbox"]:not([data-automation-id="selectedItemList"])')
        && el.querySelector(REMOVE)
        && !el.parentElement?.closest(CHIPS));
    }
    const texts = [];
    for (const row of rows) {
      const t = chipText(row);
      if (t && t.length <= 200 && !texts.includes(t)) texts.push(t);
    }
    if (texts.length) { found = texts; break; }
  }
  return found;
}
"""


_TAG_INPUT_JS = r"""
el => {
  if (!el || el.tagName !== 'INPUT') return false;
  const sel = '.react-tagsinput,[class*="tagsinput" i],[class*="tags-input" i],'
    + '[class*="tag-input" i],[class*="taginput" i],.bootstrap-tagsinput,.tagify';
  try { if (el.closest(sel)) return true; } catch (_) {}
  return /\b(press|hit|and)\s+enter\b|enter to add/i.test(String(el.getAttribute('placeholder') || ''));
}
"""


class MultiSelectMixin(FormEngineConstants):
    MULTI_SELECT_COMMIT_BUDGET_MS = 1500

    def _is_multi_select(self, target: Locator, field: DetectedField) -> bool:
        if bool(getattr(field, "multiple", False)):
            return True
        try:
            return bool(target.evaluate(MULTI_SELECT_JS))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_is_multi_select")
            return False

    _SELECT_ALL_JS = r"""
    (el) => {
      const rx = /^(select all|all|alle(s)? (auswählen|wählen)|tout sélectionner|tout selectionner|seleccionar todo|selecionar tudo|seleziona tutto|hepsini seç|tümünü seç|alles selecteren)$/i;
      const owned = (el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || '').split(/\s+/)
        .map(id => id && document.getElementById(id)).filter(Boolean);
      const lists = owned.length ? owned : [...document.querySelectorAll('[role=listbox][aria-multiselectable="true"]')]
        .filter(l => l.getBoundingClientRect().height > 0);
      for (const list of lists) {
        let box = list;
        for (let i = 0; box && i < 4; i++, box = box.parentElement) {
          const hit = [...box.querySelectorAll('input[type=checkbox],[role=checkbox],[role=option],button,label')]
            .find(n => rx.test(String(n.getAttribute('aria-label') || n.innerText || '').trim()));
          if (hit) { hit.setAttribute('data-eaa-select-all', '1'); return true; }
        }
      }
      return false;
    }
    """

    def _press_select_all(self, target: Locator) -> bool:
        """Tick the list's own "Select all"; True when every row then reads selected."""
        try:
            self._open_multi_select_fresh(target)
            if not target.evaluate(self._SELECT_ALL_JS):
                return False
            self._scope.locator('[data-eaa-select-all="1"]').first.click(timeout=2000)
            self.page.wait_for_timeout(400)
            done = bool(self.page.evaluate(
                """() => { const rows = [...document.querySelectorAll('[role=listbox][aria-multiselectable="true"] [role=option]')];
                  return rows.length > 0 && rows.every(r => r.getAttribute('aria-selected') === 'true'); }"""
            ))
            self._close_multi_select_menu(target)
            return done or "__ALL__" in self._multi_select_chips(target)
        except Exception as _obs_exc:  # noqa: BLE001 - row by row still works
            obs.swallowed(_obs_exc, "_press_select_all")
            return False

    def _multi_select_chips(self, target: Locator) -> list[str]:
        try:
            return [str(x) for x in (target.evaluate(_CHIPS_JS) or []) if str(x).strip()]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_multi_select_chips")
            return []

    @staticmethod
    def _chip_holds(chips: list[str], item: str) -> bool:
        """Does one chip say ``item``? Whole words only, never a fragment."""
        wanted = normalize_text(item)
        if not wanted:
            return False
        if "__ALL__" in chips:
            return True
        # A hidden value code for the country: "TR" / "TUR" / "792" is Turkey.
        try:
            from ..country_names import is_home_country

            if is_home_country(item) and any(
                    re.match(applicant.home().value_pattern, str(c), re.I) for c in chips):
                return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_chip_holds.country_code")
        # "PAYROLL (CONSULTANCY)" IS NOT "PAYROLL (NO CONSULTANCY)": one word
        # turns it round, and the third i4m row was taken as already chosen.
        turned = lambda text: bool(re.search(r"\b(?:no|not|non|without|never|kein\w*|nicht|ohne|geen|niet|zonder|sans|pas|sin|degil)\b", text))
        chips = [c for c in chips if turned(normalize_text(c)) == turned(wanted)]
        for chip in chips:
            have = normalize_text(chip)
            if have == wanted:
                return True
            short, long_ = sorted((have, wanted), key=len)
            if len(short) >= 4 and f" {short} " in f" {long_} ":
                return True
        return find_option(item, list(chips), threshold=0.9) is not None if chips else False

    def _press_painted_rows(self, target, labels: list[str]) -> bool:
        """Choose every row of a painted multi list (OTYS) in one open list.

        Opened and pressed once per choice, the list stayed open over its own
        rows, a press landed twice and took the choice back: i4m's "I want to
        work as" ended with 0 chosen (user, 2026-12-27). A row the select
        already holds is not touched; the select must hold them all at the end.
        """
        try:
            return bool(target.evaluate(r"""async (el, labels) => {
              const norm = v => String(v || '').replace(/\s+/g, ' ').trim().toLowerCase();
              const box = el.closest('.select.multiple');
              if (!box || !el.multiple) return false;
              const rest = () => new Promise(r => setTimeout(r, 120));
              const press = n => ['mousedown', 'mouseup', 'click'].forEach(t =>
                n.dispatchEvent(new MouseEvent(t, {bubbles: true, cancelable: true, view: window})));
              const held = o => [...el.selectedOptions].some(s => s.value === o.value);
              const opener = box.querySelector('.active_options_wrapper');
              const shown = () => [...box.querySelectorAll('.option')].some(r => r.offsetWidth > 0);
              const wanted = labels.map(l => [...el.options].find(o => norm(o.text) === norm(l)));
              if (!opener || wanted.some(o => !o)) return false;
              if (!shown()) { press(opener); await rest(); }
              for (const option of wanted) {
                if (held(option)) continue;
                const row = [...box.querySelectorAll('.option')].find(r => r.getAttribute('value') === option.value);
                if (!row) return false;
                press(row); await rest();
              }
              if (shown()) { press(opener); await rest(); }
              return wanted.every(held);
            }""", labels))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_press_painted_rows")
            return False

    def _multi_select_matches(self, field: DetectedField, expected: str) -> bool:
        """Verified when every listed answer is a chip of this control."""
        try:
            target = self.field_locator(field.key)
            if not target.count():
                return False
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_multi_select_matches.locate")
            return False
        chips = self._multi_select_chips(target)
        options = list(field.options or [])
        # A part the list never offered cannot be a chip; the writer skipped it.
        wanted = [
            item for item in self._split_listed_answer(split_multi_answer(expected), options)
            if not options or find_option(item, options) or self._chip_holds(chips, item)
        ]
        return bool(wanted) and all(
            self._chip_holds(chips, find_option(item, options) or item if options else item)
            for item in wanted
        )

    def _record_list_answer(self, field: DetectedField) -> str | None:
        """The whole answer a list question is owed, when a rule fixes it.

        Language list -> every record language the list offers. Site/location
        list -> every offered site (Orbital "Ubicaciones": 10 sites, one ticked).
        """
        if self._is_language_list_field(field):
            return self._language_list_answer(field)
        options = list(field.options or [])
        kind = "multiselect" if getattr(field, "multiple", False) else field.kind
        if (
            classify_intent(field.label, "", kind=field.kind, options=options) == "JOB_LOCATION_PREFERENCE"
            or _is_job_location_preference(field.label)
        ):
            return plural_location_value(field.label, options, kind)
        return skill_checklist_value(field.label, options, kind)

    def _multi_select_short_of_record(self, field: DetectedField) -> bool:
        """A list missing an option its rule puts in it (``_record_list_answer``).

        A receipt proves only what was written: careers-page.com "Languages:"
        held one chip, "Turkish", matched its receipt and passed the submit
        gate while the record holds three languages; Orbital's location group
        went out with one site of ten. Only rows the list offers count. A
        choice the operator made during a pause stays theirs.
        """
        if not field.options or not (
            getattr(field, "multiple", False) or field.kind == "checkbox_group"
        ):
            return False
        if self._operation_key(field) in getattr(self, "_manual_locked_operations", {}):
            return False
        record = self._record_list_answer(field)
        if not record:
            return False
        # ONLY LANGUAGE AND LOCATION LISTS ARE OWED WHOLE. A skills/sector
        # list answered from the record (PROFILE_CHECKLIST) holds what the
        # applicant has; the gate demanded every row -- Rauland's
        # "environments" wanted Healthcare/Government/Telecom ticked -- and
        # blocked Next on a true answer.
        if not self._is_language_list_field(field):
            options = list(field.options or [])
            location = (
                classify_intent(field.label, "", kind=field.kind, options=options) == "JOB_LOCATION_PREFERENCE"
                or _is_job_location_preference(field.label)
            )
            hiring = engagement_list_value(str(field.label or ""), options, "multiselect")
            written = getattr(self, "_completed_operations", {}).get(self._operation_key(field))
            if not location and not hiring and written:
                return False
        else:
            # "Language(s) you are PROFICIENT in" does not owe the A2 language:
            # the truth gate left it out and this gate then asked for it for
            # ever (BRP, 2026-12-25). Both read the record the same way.
            from .answer_selection import _held_languages_only

            record = _held_languages_only(self, field, record) or record
        try:
            if field.kind == "checkbox_group":
                return not self._live_field_matches(field, record)
            return not self._multi_select_matches(field, record)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_multi_select_short_of_record")
            return False

    def _await_multi_chip(self, target: Locator, item: str, budget_ms: int | None = None) -> bool:
        deadline = time.monotonic() + (budget_ms or self.MULTI_SELECT_COMMIT_BUDGET_MS) / 1000.0
        while True:
            self.page.wait_for_timeout(120)
            try:
                self._scope.evaluate(
                    "() => new Promise(r=>{requestAnimationFrame(r);setTimeout(r,100)})"
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_await_multi_chip.raf")
            if self._chip_holds(self._multi_select_chips(target), item):
                return True
            if time.monotonic() >= deadline:
                return False

    def _open_multi_select_fresh(self, target: Locator) -> None:
        """A fresh list: close an open panel first, then open it by click."""
        if str(self._popup_expanded_state(target)) == "true":
            try:
                self.page.keyboard.press("Escape")
                self.page.wait_for_timeout(160)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_open_multi_select_fresh.escape")
        try:
            target.click(timeout=1500)
        except Exception:
            try:
                target.focus(timeout=800)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_open_multi_select_fresh.focus")
        self.page.wait_for_timeout(250)
        # A focused react-select toggles on click: after a chip is committed
        # the same click CLOSES the menu it should open (measured on Greenhouse).
        # ArrowDown opens an ARIA combobox and removes nothing.
        if str(self._popup_expanded_state(target)) == "false":
            try:
                target.press("ArrowDown", timeout=900)
                self.page.wait_for_timeout(250)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_open_multi_select_fresh.arrow")
        self._await_owned_popup_rows(target, 900)

    def _type_multi_select_term(self, target: Locator, term: str) -> bool:
        """Type into the box WITHOUT a Backspace/Delete: those remove a chip."""
        try:
            if str(target.input_value(timeout=900) or ""):
                target.fill("", timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_multi_select_term.clear")
            return False
        if not self._type_keystrokes(target, term):
            return False
        try:
            return normalize_text(str(target.input_value(timeout=900) or "")) == normalize_text(term)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_type_multi_select_term.read")
            return True

    @staticmethod
    def _split_listed_answer(wanted: list[str], options: list[str]) -> list[str]:
        """A prose list is several answers, when the list offers each part.

        The model wrote careers-page.com Languages as "Turkish (Native),
        English (C1), German (A2)" -- one part, no ``||`` -- and it was typed
        whole into the search box. An option that itself holds a comma
        ("Catalan; Valencian", "Antiguan, Barbudan (...)") is kept whole: the
        split is used only when the whole text is not an option and at least
        two of its parts are.
        """
        if len(wanted) != 1 or not options:
            return wanted
        whole = wanted[0]
        if any(normalize_text(whole) == normalize_text(option) for option in options):
            return wanted
        parts = [p.strip() for p in re.split(r"[,;\n]+|\s+(?:and|und|et|y|ve)\s+", whole) if p.strip()]
        listed = [p for p in parts if find_option(p, options)]
        return listed if len(listed) >= 2 else wanted

    def _multi_select_open(self, target: Locator) -> bool:
        try:
            return bool(target.evaluate(
                "el => el.closest('[aria-expanded]')?.getAttribute('aria-expanded') === 'true'"
                " || Boolean(el.closest('.select2-container--open,.chosen-with-drop,"
                ".selectize-control .dropdown-active,.ts-wrapper.dropdown-active,.choices.is-open'))"
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_multi_select_open")
            return False

    def _close_multi_select_menu(self, target: Locator) -> None:
        """Close THIS widget's list, and only if it is open.

        A blind page Escape is not a close on select2: its inline search box
        runs a query on every key-up, so Escape on a CLOSED multi-select opened
        it again (measured on careers-page.com: locator Escape 2 -> 0 open,
        the page Escape after it 0 -> 2). The list stayed over the next fields.
        """
        for _ in range(2):
            if not self._multi_select_open(target):
                return
            try:
                target.press("Escape", timeout=900)
                self.page.wait_for_timeout(200)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_close_multi_select_menu")
                return
        if self._multi_select_open(target):
            try:
                target.evaluate("el => el.blur()")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_close_multi_select_menu.blur")

    def _leave_multi_select_box_empty(self, target: Locator) -> None:
        try:
            if str(target.input_value(timeout=600) or ""):
                target.fill("", timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_leave_multi_select_box_empty")

    def _is_tag_input(self, target: Locator) -> bool:
        try:
            return bool(target.evaluate(_TAG_INPUT_JS))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_is_tag_input")
            return False

    def _add_tag_item(self, target: Locator, item: str) -> bool:
        """A tag box has no list: the tag is typed and committed with Enter."""
        try:
            target.click(timeout=1200)
            target.fill(item, timeout=900)
            target.press("Enter", timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_add_tag_item")
            return False
        return self._await_multi_chip(target, item, 800)

    def _add_multi_select_item(
        self, target: Locator, field: DetectedField, item: str,
        term: str | None = None, wait_ms: int = 2400,
    ) -> bool:
        if self._is_tag_input(target):
            return self._add_tag_item(target, item)
        # 1. The row is on screen: click it.
        self._open_multi_select_fresh(target)
        visible = self._visible_dropdown_option_texts(target)
        if visible and find_option(item, visible, threshold=0.68):
            if self._click_visible_dropdown_choice(target, item, [item]):
                if self._await_multi_chip(target, item):
                    return True
        # 2. The row is only reachable by typing (filter / virtual list /
        #    Workday search-on-Enter).
        try:
            enter_search = bool(target.evaluate(
                "el => !!el.closest('[data-automation-id=\"multiselectInputContainer\"]')"
            ))
        except Exception:
            enter_search = False
        if self._popup_expanded_state(target) != "true":
            self._open_multi_select_fresh(target)
        if not self._type_multi_select_term(target, term or item):
            self._leave_multi_select_box_empty(target)
            return False
        if enter_search:
            self._submit_search_term(target)
        rows = self._wait_for_real_dropdown_options(wait_ms, target)
        if rows and self._click_visible_dropdown_choice(target, item, [item]):
            if self._await_multi_chip(target, item):
                return True
        # Workday commits a single search hit on Enter by itself.
        if self._await_multi_chip(target, item, 500):
            return True
        self._leave_multi_select_box_empty(target)
        return False

    @staticmethod
    def _options_are_partial(options: list[str]) -> bool:
        return any(
            re.search(r"loading more|load more|searching|daha fazla|mehr laden|weitere laden|lade mehr|mehr ergebnisse|wird gesucht|chargement|cargando|caricamento|meer laden|carregando|wczytywanie", str(o), re.I)
            for o in options
        )

    def _search_missing_item(self, target: Locator, field: DetectedField, item: str) -> str | None:
        """Search a paged list; return the row that was added, or None.

        The answer and the row may say the same thing differently: R&S
        Nationality offers "TR - Turkish" for "Türkiye", and searches
        "Tur" (not "Tür"). The row is recognised by any of the item's
        names as a whole word.
        """
        try:
            from ..ai.policy_location import _country_aliases
            aliases = [a for a in _country_aliases(item, demonyms=True) if a]
        except Exception:  # noqa: BLE001
            aliases = []
        # A record key ("active_directory") is searched as words.
        item = re.sub(r"[_]+", " ", str(item)).strip()
        names = list(dict.fromkeys([item] + aliases))
        name_rx = [re.compile(rf"(?<![a-z]){re.escape(normalize_text(n))}(?![a-z])") for n in names if normalize_text(n)]
        stem = normalize_text(item)[:3]
        for term in [t for t in dict.fromkeys([item, stem]) if t]:
            self._check_cancelled()
            self._open_multi_select_fresh(target)
            if not self._type_multi_select_term(target, term):
                self._leave_multi_select_box_empty(target)
                continue
            self._wait_for_real_dropdown_options(6000, target)
            texts = list(self._visible_dropdown_option_texts(target) or [])
            # The row that IS the name first: "Linux" before "Advanced Linux
            # Sound Architecture" (Siemens skills search).
            exact = {normalize_text(n) for n in names}
            # A longer row only when it barely adds to the name: "Networking"
            # is not "Brocade Fibre Channel Networking".
            # ...and not a different trade: "Business Networking" is not the
            # applicant's networking (Siemens skills, 2026-11-13).
            soft = {"business", "social", "sales", "event", "events", "professional", "people", "community", "media"}
            row = next((t for t in texts if normalize_text(t) in exact), None) or next(
                (t for t in texts if any(rx.search(normalize_text(t)) for rx in name_rx)
                 and len(normalize_text(t).split()) <= max(len(normalize_text(n).split()) for n in names) + 1
                 and not (set(normalize_text(t).split()) - set(normalize_text(item).split())) & soft), None)
            if row and self._click_visible_dropdown_choice(target, row, [row]) and self._await_multi_chip(target, row):
                print(f"      [MULTI-SELECT] {field.label[:50]}: arandı ({term}) ve eklendi: {row[:40]}")
                return row
            self._leave_multi_select_box_empty(target)
        return None

    def _remove_multi_chip(self, target: Locator, chip: str) -> bool:
        """Take one chip off: its own remove control, else its row again.

        GameArt (Tally): a resumed form kept ten earlier choices on a
        "Choose 3" list; the three answers were added beside them and the form
        said "Maximum 3". Tally pills have no x -- the open list un-ticks a
        row clicked a second time.
        """
        # SmartRecruiters <spl-multiselect-autocomplete>: the chip is an
        # spl-tag in shadow roots with its own .c-spl-tag-delete. The generic
        # walk below climbed out to the shared form and deleted ANOTHER list's
        # chip (Kanz: removing "Spanish" from Languages took "Engineering" off
        # Job functions).
        try:
            spl = str(target.evaluate(
                r"""(node, text) => {
                  const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
                  let host = null;
                  for (let n = node, i = 0; n && i < 12; i++) {
                    if (/^spl-multiselect/i.test(String(n.tagName || ''))) { host = n; break; }
                    n = n.parentElement || (n.getRootNode && n.getRootNode().host) || null;
                  }
                  if (!host) return 'no-host';
                  let hit = null;
                  const walk = (r, d) => { if (!r || d > 6 || hit) return; for (const c of r.querySelectorAll('*')) {
                    c.removeAttribute && c.removeAttribute('data-eaa-chip-remove');
                    if (!hit && c.tagName === 'SPL-TAG') {
                      const label = clean(c.getAttribute('label') || c.shadowRoot?.querySelector('.c-spl-tag-label')?.textContent);
                      if (label === clean(text)) hit = c.shadowRoot?.querySelector('.c-spl-tag-delete,button');
                    }
                    if (c.shadowRoot) walk(c.shadowRoot, d + 1); } };
                  walk(host.shadowRoot, 0);
                  if (!hit) return 'none';
                  hit.setAttribute('data-eaa-chip-remove', '1');
                  return 'marked';
                }""",
                chip,
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_remove_multi_chip.spl")
            spl = "no-host"
        if spl != "no-host":
            if spl != "marked":
                return False
            try:
                self._scope.locator('[data-eaa-chip-remove="1"]').first.click(timeout=1200)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_remove_multi_chip.spl_click")
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                self.page.wait_for_timeout(150)
                if not self._chip_holds(self._multi_select_chips(target), chip):
                    return True
            return False
        try:
            marked = bool(target.evaluate(
                r"""(node, text) => {
                  const clean = v => String(v || '').replace(/[\u200b\u2060\ufeff]/g,'').replace(/\s+/g, ' ').trim();
                  const REMOVE = 'button,[role="button"],[aria-label*="remove" i],[aria-label*="delete" i],[class*="remove" i],[class*="delete" i]';
                  document.querySelectorAll('[data-eaa-chip-remove]').forEach(x => x.removeAttribute('data-eaa-chip-remove'));
                  let owner = node.parentElement;
                  for (let depth = 0; owner && depth < 7; depth++, owner = owner.parentElement) {
                    const hit = [...owner.querySelectorAll(REMOVE)].find(x =>
                      x !== node && !x.closest('[role="option"],[role="listbox"]')
                      && clean(x.parentElement?.innerText || '').replace(/\s*[x×]\s*$/i, '') === clean(text));
                    if (hit) { hit.setAttribute('data-eaa-chip-remove', '1'); return true; }
                    if (owner.querySelector('input:not([type="hidden"]),select,textarea') && depth > 1) break;
                  }
                  return false;
                }""",
                chip,
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_remove_multi_chip.mark")
            marked = False
        if marked:
            try:
                self._scope.locator('[data-eaa-chip-remove="1"]').first.click(timeout=1200)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_remove_multi_chip.click")
        else:
            self._open_multi_select_fresh(target)
            visible = self._visible_dropdown_option_texts(target)
            if not (visible and find_option(chip, visible, threshold=0.9)):
                return False
            self._click_visible_dropdown_choice(target, chip, [chip])
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            self.page.wait_for_timeout(150)
            if not self._chip_holds(self._multi_select_chips(target), chip):
                return True
        return False

    def _fill_multi_select(self, target: Locator, field: DetectedField, answer: str) -> None:
        wanted = split_multi_answer(answer)
        if (
            len(wanted) == 1 and not field.options and re.search(r"[,;\n]", wanted[0])
            and self._is_tag_input(target)
        ):
            # "Windows Server, Active Directory, Linux" is three tags, not one.
            wanted = [part.strip() for part in re.split(r"[,;\n]+", wanted[0]) if part.strip()]
        if not wanted:
            raise RuntimeError(f"Çoklu seçim cevabı boş: {field.label}")
        try:
            is_select = str(target.evaluate("el => el.tagName") or "").upper() == "SELECT"
        except Exception:
            is_select = False
        options = list(field.options or [])
        if not options and not is_select:
            options = list(self._discover_live_options(field) or [])
        if not options and not is_select:
            # A selectize box read once as an empty search box is never read
            # again (Cartrack "Dostępność": od zaraz / do 2 tygodni ...), and
            # "Immediately" was typed into a list that only spells it Polish.
            try:
                self._open_multi_select_fresh(target)
                options = [o for o in (self._visible_dropdown_option_texts(target) or []) if str(o).strip()]
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_fill_multi_select.open_rows")
        # A TAG BOX HAS NO ROWS OF ITS OWN: two rows of the list next to it
        # were read as its options and "None" was never typed (Paylocity,
        # 2026-12-25).
        if options and not is_select and not any(find_option(w, options) for w in wanted) and self._is_tag_input(target):
            options = []
        wanted = self._split_listed_answer(wanted, options)
        chips = self._multi_select_chips(target)
        # EVERY ROW WANTED AND THE LIST OFFERS "SELECT ALL": one press.
        if (
            not is_select and len(options) >= 2
            and all(find_option(option, wanted) for option in options)
            and self._press_select_all(target)
        ):
            print(f"      [MULTI-SELECT] {field.label[:50]}: 'Select all' ile {len(options)} şık seçildi")
            return

        if is_select:
            labels = list(chips)
            for item in wanted:
                row = find_option(item, options) if options else item
                if row and not self._chip_holds(labels, row):
                    labels.append(row)
            # A hidden <select multiple> (OTYS "Availability") cannot take
            # select_option: it waits for visibility and times out.
            try:
                hidden = not target.is_visible(timeout=200)
            except Exception:  # noqa: BLE001
                hidden = False
            if hidden and labels and self._press_painted_rows(target, labels):
                pass  # every row was pressed in the site's own list
            elif hidden and labels and all(self._sync_painted_select(field, label) for label in labels):
                pass  # the site's painted list wrote its own hidden select
            elif hidden:
                target.evaluate(r'''(el, labels) => {
              const want = labels.map(v => String(v).replace(/\s+/g, ' ').trim().toLowerCase());
              for (const o of el.options) o.selected = want.includes(String(o.text).replace(/\s+/g, ' ').trim().toLowerCase());
              el.dispatchEvent(new Event('input', {bubbles: true}));
              el.dispatchEvent(new Event('change', {bubbles: true}));
              return [...el.selectedOptions].map(o => o.text);
            }''', labels)
            else:
                target.select_option(label=labels)
        else:
            found_rows: dict[str, str] = {}
            for item in wanted:
                self._check_cancelled()
                if self._chip_holds(chips, item):
                    continue
                # react-select drops a chosen row from its menu, so a row that
                # is missing now may already be a chip under its own spelling.
                row = find_option(item, options) if options else None
                if options and row is None:
                    # A list the server pages ("Loading more results...")
                    # shows its first rows only: R&S Nationality held
                    # 11 of ~250 and "TR - Turkish" came only from a search.
                    # Deloitte's Nationality shows ten rows and finds the rest by
                    # typing; "Turkey" was declared missing without a search.
                    from ..country_names import is_home_country

                    # A SEARCH BOX SAYS THE LIST IS THE SERVER'S. Siemens
                    # (Avature select2 "Start typing the skills that you have")
                    # opened on its first rows; "Linux" came only from typing
                    # and all ten skills were declared missing (2026-11-10).
                    try:
                        searchable = bool(target.evaluate(
                            "el => el.getAttribute('aria-autocomplete') === 'list'"
                            " || el.getAttribute('role') === 'searchbox'"
                            " || /select2-search__field/.test(el.className || '')"))
                    except Exception:  # noqa: BLE001
                        searchable = False
                    found = self._search_missing_item(target, field, item) if (
                        self._options_are_partial(options) or is_home_country(str(item))
                        or searchable or len(options) >= 20) else None
                    if found:
                        found_rows[item] = found
                        chips = self._multi_select_chips(target)
                        continue
                    print(f"      [MULTI-SELECT] {field.label[:50]}: listede yok, atlandı: {item[:40]}")
                    continue
                if not self._add_multi_select_item(target, field, row or item):
                    print(f"      [MULTI-SELECT] {field.label[:50]}: eklenemedi: {(row or item)[:40]}")
                chips = self._multi_select_chips(target)
            # A searched row stands for its answer from here on.
            wanted = [found_rows.get(item, item) for item in wanted]
            # THE ANSWER IS THE WHOLE LIST. A chip no answer names (a resumed
            # draft, a CV parser) comes off; the rows are the record.
            rows = [find_option(item, options) or item for item in wanted] if options else list(wanted)
            # A SKILLS BOX KEEPS WHAT THE CV PARSE ADDED: those chips are the
            # applicant's own skills (Google Careers: 37 removals tried, each
            # failed, for a list that was true).
            keep_extra = bool(re.search(r"skill|kompetenz|f(?:ä|a)higkeit|competen|comp(?:é|e)tence|habilidad|yetenek|beceri",
                                        str(field.label or ""), re.I))
            for chip in ([] if keep_extra else list(chips)):
                if any(self._chip_holds([chip], row) for row in rows):
                    continue
                self._check_cancelled()
                if not self._remove_multi_chip(target, chip):
                    print(f"      [MULTI-SELECT] {field.label[:50]}: fazla seçim kaldırılamadı: {chip[:40]}")
            # PILLS WITHOUT AN x LEAVE THROUGH BACKSPACE. Tally (BlueOcean) hides a
            # picked row from its list, so neither an x nor the row can take an
            # old pill off: a "Choose 3" box held 11 and said "Maximum 3". The
            # empty box's Backspace removes the last pill -- clear it, then put
            # back the answer's rows.
            if not keep_extra:
                left = [c for c in self._multi_select_chips(target)
                        if not any(self._chip_holds([c], row) for row in rows)]
                try:
                    typing_box = str(target.evaluate("el => el.tagName") or "").upper() == "INPUT"
                except Exception:  # noqa: BLE001
                    typing_box = False
                if left and typing_box:
                    try:
                        # Focus, not click: the open list covers the box and a
                        # click there times out (or picks a row).
                        self._close_multi_select_menu(target)
                        target.evaluate("el => { el.focus(); if (el.value) { el.value = ''; } }")
                        for _ in range(60):
                            if not self._multi_select_chips(target):
                                break
                            target.press("Backspace", timeout=1500)
                            self.page.wait_for_timeout(120)
                        print(f"      [MULTI-SELECT] {field.label[:50]}: {len(left)} fazla seçim Backspace ile temizlendi")
                        for row in rows:
                            self._check_cancelled()
                            if not self._chip_holds(self._multi_select_chips(target), row):
                                self._add_multi_select_item(target, field, row)
                    except Exception as _obs_exc:  # noqa: BLE001
                        obs.swallowed(_obs_exc, "_fill_multi_select.backspace_clear")
            self._close_multi_select_menu(target)

        chips = self._multi_select_chips(target)
        expected = [
            find_option(item, options) or item for item in wanted
            if not options or find_option(item, options) or self._chip_holds(chips, item)
        ]
        absent = [item for item in expected if not self._chip_holds(chips, item)]
        obs.event(
            "field.multi_select", level="WARNING" if absent or not expected else "INFO",
            label=str(field.label or "")[:120], wanted=wanted[:20], chips=chips[:30],
            absent=absent[:20],
        )
        if not expected or absent:
            raise RuntimeError(
                f"Çoklu seçim tamamlanmadı: {field.label}; eksik={absent or wanted}; seçili={chips}"
            )
        print(f"      [MULTI-SELECT] {field.label[:50]}: {len(chips)} seçili -> {' | '.join(chips)[:160]}")
