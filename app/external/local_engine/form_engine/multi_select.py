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

import time

from .... import obs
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
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  if (node.tagName === 'SELECT') return Boolean(node.multiple);
  if (node.getAttribute('aria-multiselectable') === 'true') return true;
  const owned = clean(`${node.getAttribute('aria-controls') || ''} ${node.getAttribute('aria-owns') || ''}`)
    .split(' ').filter(Boolean).map(id => document.getElementById(id)).filter(Boolean);
  if (owned.some(el => el.getAttribute('aria-multiselectable') === 'true')) return true;
  try {
    return Boolean(node.closest(
      '[class*="value-container--is-multi"],[class*="ValueContainer--is-multi"],'
      + '[data-automation-id="formField-skills"],.ant-select-multiple,'
      + '.select2-selection--multiple,.select2-container--multiple,.chosen-container-multi,'
      + '.selectize-control.multi,.ts-wrapper.multi,[data-type="select-multiple"],'
      + '.MuiAutocomplete-root:has(.MuiAutocomplete-tag),.v-select--chips,.v-select--multiple'
    ));
  } catch (_) { return false; }
}
"""

# The chips of THIS control only: the walk stops before an ancestor that holds
# another control, so a neighbour's chip is never read as this answer.
_CHIPS_JS = r"""
node => {
  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
  if (node.tagName === 'SELECT') {
    return [...(node.selectedOptions || [])].map(o => clean(o.text)).filter(Boolean);
  }
  const LABELS = '[class*="multi-value__label" i],[class*="multiValue__label" i],'
    + '[class*="MultiValueLabel" i],[data-automation-id="selectedItem"],'
    + '.MuiChip-label,.ant-select-selection-item-content,.select2-selection__choice__display,'
    + '.search-choice > span,.choices__list--multiple .choices__item,.ts-control > .item,'
    + '.selectize-input > .item,.v-chip__content';
  const CHIPS = '[class*="multi-value" i],[class*="multiValue" i],.select2-selection__choice,'
    + '[class*="chip" i],[class*="pill" i],[class*="token" i],[class*="tag" i]';
  const REMOVE = 'button,[role="button"],[aria-label*="remove" i],[aria-label*="delete" i],'
    + '[class*="remove" i],[class*="delete" i],svg';
  const chipText = el => {
    const copy = el.cloneNode(true);
    copy.querySelectorAll(REMOVE).forEach(x => x.remove());
    return clean(copy.innerText || copy.textContent || '');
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
        for chip in chips:
            have = normalize_text(chip)
            if have == wanted:
                return True
            short, long_ = sorted((have, wanted), key=len)
            if len(short) >= 4 and f" {short} " in f" {long_} ":
                return True
        return find_option(item, list(chips), threshold=0.9) is not None if chips else False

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
            item for item in split_multi_answer(expected)
            if not options or find_option(item, options) or self._chip_holds(chips, item)
        ]
        return bool(wanted) and all(
            self._chip_holds(chips, find_option(item, options) or item if options else item)
            for item in wanted
        )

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

    def _leave_multi_select_box_empty(self, target: Locator) -> None:
        try:
            if str(target.input_value(timeout=600) or ""):
                target.fill("", timeout=900)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_leave_multi_select_box_empty")

    def _add_multi_select_item(self, target: Locator, field: DetectedField, item: str) -> bool:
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
        if not self._type_multi_select_term(target, item):
            self._leave_multi_select_box_empty(target)
            return False
        if enter_search:
            self._submit_search_term(target)
        rows = self._wait_for_real_dropdown_options(2400, target)
        if rows and self._click_visible_dropdown_choice(target, item, [item]):
            if self._await_multi_chip(target, item):
                return True
        # Workday commits a single search hit on Enter by itself.
        if self._await_multi_chip(target, item, 500):
            return True
        self._leave_multi_select_box_empty(target)
        return False

    def _fill_multi_select(self, target: Locator, field: DetectedField, answer: str) -> None:
        wanted = split_multi_answer(answer)
        if not wanted:
            raise RuntimeError(f"Çoklu seçim cevabı boş: {field.label}")
        try:
            is_select = str(target.evaluate("el => el.tagName") or "").upper() == "SELECT"
        except Exception:
            is_select = False
        options = list(field.options or [])
        if not options and not is_select:
            options = list(self._discover_live_options(field) or [])
        chips = self._multi_select_chips(target)

        if is_select:
            labels = list(chips)
            for item in wanted:
                row = find_option(item, options) if options else item
                if row and not self._chip_holds(labels, row):
                    labels.append(row)
            target.select_option(label=labels)
        else:
            for item in wanted:
                self._check_cancelled()
                if self._chip_holds(chips, item):
                    continue
                # react-select drops a chosen row from its menu, so a row that
                # is missing now may already be a chip under its own spelling.
                row = find_option(item, options) if options else None
                if options and row is None:
                    print(f"      [MULTI-SELECT] {field.label[:50]}: listede yok, atlandı: {item[:40]}")
                    continue
                if not self._add_multi_select_item(target, field, row or item):
                    print(f"      [MULTI-SELECT] {field.label[:50]}: eklenemedi: {(row or item)[:40]}")
                chips = self._multi_select_chips(target)
            self._close_open_menu()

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
