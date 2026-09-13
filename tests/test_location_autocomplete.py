"""Lever's "Current location" box: why a pasted city was never selected.

Three real runs stopped on the same field with the same message --
``Current location ✱ (alan dolu/seçili görünmedi)`` -- and the saved snapshot
(``data/external_debug/local/*_manual_field_unrecoverable.html``) shows why:

    <input class="location-input" id="location-input" name="location" required>
    <input id="selected-location" type="hidden" name="selectedLocation" value="">
    <div class="dropdown-container" style="display:none">
      <div class="dropdown-results"></div>       <- <div class="dropdown-location"> rows
      <div class="dropdown-no-results">...</div>
      <div class="dropdown-loading-results">...</div>
    </div>

``Locator.fill()`` assigns the value and dispatches one ``input`` event. The
widget queries on keystrokes, so nothing was ever searched for, no row was ever
offered, and ``selectedLocation`` stayed empty while the visible box read
"İstanbul, TUR" -- filled, but not selected.

    .venv/Scripts/python.exe -m unittest tests.test_location_autocomplete
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.form_engine import FormEngine  # noqa: E402
from app.external.local_engine.models import DetectedField  # noqa: E402
from app.external.local_engine.utils import normalize_text  # noqa: E402

#: What Lever answers for "İstanbul", in the order the screenshot showed them.
ISTANBUL_ROWS = ["İstanbul, Fatih, İstanbul, TUR", "İstanbul, TUR"]


class FakeWidget:
    """Lever's location box, reduced to the behaviour that broke.

    ``assign`` is ``fill()``: the value changes and nothing is searched for.
    ``keypress`` is a real key event: the value changes AND the widget queries.
    """

    def __init__(self, rows: list[str], *, suppress_first_query: bool = False):
        self.rows = rows
        self.value = ""
        self.open_rows: list[str] = []
        self.selected = ""          # input#selected-location
        self.keystrokes = 0
        self.queries = 0
        # Models a debounce that swallows the opening burst: the list appears
        # only once the text is edited in place. This is the "type it and click
        # once more" case the nudge exists for.
        self.suppress_first_query = suppress_first_query
        self._edited = False
        self.marked = ""          # the row the option scan tagged for clicking

    def assign(self, text: str) -> None:
        self.value = str(text)
        self.open_rows = []

    def keypress(self, char: str) -> None:
        self.keystrokes += 1
        if char == "\b":
            self.value = self.value[:-1]
            self._edited = True
        else:
            self.value += char
        self._query()

    def clear(self) -> None:
        self.value = ""
        self.open_rows = []

    def _query(self) -> None:
        prefix = normalize_text(self.value)[:4]
        if not prefix or (self.suppress_first_query and not self._edited):
            self.open_rows = []
            return
        self.queries += 1
        self.open_rows = [r for r in self.rows if normalize_text(r).startswith(prefix)]

    def pick(self, row: str) -> None:
        self.selected = row
        self.value = row
        self.open_rows = []


class FakeLocator:
    """Just enough Playwright surface for the autocomplete path."""

    def __init__(self, widget: FakeWidget, *, keystrokes_work: bool = True,
                 types_at_most: int | None = None):
        self.widget = widget
        self.keystrokes_work = keystrokes_work
        self.types_at_most = types_at_most

    # -- typing ---------------------------------------------------------
    def press_sequentially(self, text: str, delay: int = 0) -> None:
        if not self.keystrokes_work:
            raise RuntimeError("press_sequentially unavailable")
        limit = len(text) if self.types_at_most is None else self.types_at_most
        for char in text[:limit]:
            self.widget.keypress(char)

    def type(self, text: str, delay: int = 0, timeout: int | None = None) -> None:
        self.press_sequentially(text, delay=delay)

    def fill(self, text: str, timeout: int | None = None) -> None:
        self.widget.assign(text)

    def press(self, key: str) -> None:
        if key == "Delete":
            self.widget.clear()
        elif key == "Backspace":
            self.widget.keypress("\b")

    def click(self, timeout: int | None = None, force: bool = False) -> None:
        pass

    def focus(self, timeout: int | None = None) -> None:
        pass

    def input_value(self, timeout: int | None = None) -> str:
        return self.widget.value

    # -- evaluate, dispatched on a marker unique to each script ----------
    def evaluate(self, script: str, arg=None):
        if "haspopup:" in script:                       # _text_autocomplete_expected
            return {"role": "", "auto": "", "haspopup": "", "expanded": "",
                    "cls": "location-input"}
        if "HTMLTextAreaElement" in script:             # _clear_text_control
            self.widget.clear()
            return None
        if "data-eaa-option-target" in script:           # _click_visible_dropdown_choice
            # The scan MARKS the row and Python clicks it with a real pointer:
            # el.click() is a method call, and widgets that listen for pointer
            # events (Lucca's lu-select) ignore it completely.
            wanted = normalize_text(
                str(arg.get("wanted") if isinstance(arg, dict) else arg)
            )
            for row in self.widget.open_rows:
                if normalize_text(row) == wanted:
                    self.widget.marked = row
                    return True
            return False
        if "const pending=" in script:                  # _dropdown_choice_committed
            # The hidden receipt, exactly as the real script now reads it.
            return bool(self.widget.selected)
        raise AssertionError(f"unexpected script: {script[:80]}")


class FakePage:
    def wait_for_timeout(self, ms: int) -> None:
        pass


class MarkedRow:
    """The row the scan tagged, as Playwright hands it back."""

    def __init__(self, widget: FakeWidget):
        self.widget = widget

    def count(self) -> int:
        return 1 if self.widget.marked else 0

    def click(self, timeout: int | None = None) -> None:
        if self.widget.marked:
            self.widget.pick(self.widget.marked)

    def evaluate(self, script: str, arg=None):
        if "removeAttribute" in script:
            self.widget.marked = ""
            return None
        raise AssertionError(f"unexpected row script: {script[:60]}")


class FakeLocatorResult:
    def __init__(self, row: MarkedRow):
        self.first = row


class FakeScope:
    def __init__(self, widget: FakeWidget):
        self.widget = widget

    def locator(self, selector: str):
        assert "data-eaa-option-target" in selector, selector
        return FakeLocatorResult(MarkedRow(self.widget))

    def evaluate(self, script: str, arg=None):
        if "dropdown-results" in script:
            return list(self.widget.open_rows)
        if "requestAnimationFrame" in script:
            return None  # Scheduling barrier; real-page commit is checked live.
        raise AssertionError(f"unexpected scope script: {script[:80]}")


def engine_for(widget: FakeWidget, target: FakeLocator) -> FormEngine:
    engine = FormEngine.__new__(FormEngine)
    engine.page = FakePage()
    engine._scope = FakeScope(widget)
    engine.field_locator = lambda key: target  # type: ignore[assignment]
    return engine


LOCATION_FIELD = DetectedField(
    key="e4",
    fingerprint="lever-location",
    kind="text",
    label="Current location ✱",
    required=True,
    context_text="SUBMIT YOUR APPLICATION",
)


class LeverLocationTests(unittest.TestCase):
    def test_a_pasted_city_is_retyped_as_keystrokes_and_selected(self) -> None:
        widget = FakeWidget(ISTANBUL_ROWS)
        target = FakeLocator(widget)
        engine = engine_for(widget, target)

        # What the caller does first, and what used to be the whole story.
        target.fill("İstanbul, TUR")
        self.assertEqual(widget.open_rows, [], "fill() must not open the list")

        committed = engine._commit_text_autocomplete(target, LOCATION_FIELD, "İstanbul, TUR")

        self.assertTrue(committed)
        self.assertGreater(widget.keystrokes, 0, "the term was never typed")
        self.assertEqual(widget.selected, "İstanbul, TUR")

    def test_a_widget_that_ignores_the_opening_burst_is_nudged(self) -> None:
        widget = FakeWidget(ISTANBUL_ROWS, suppress_first_query=True)
        target = FakeLocator(widget)
        engine = engine_for(widget, target)

        committed = engine._commit_text_autocomplete(target, LOCATION_FIELD, "İstanbul, TUR")

        self.assertTrue(committed, "delete+retype of the last character never fired")
        self.assertEqual(widget.selected, "İstanbul, TUR")

    def test_nothing_is_committed_while_the_hidden_receipt_is_empty(self) -> None:
        widget = FakeWidget([])          # the server offers no row
        target = FakeLocator(widget)
        engine = engine_for(widget, target)

        committed = engine._commit_text_autocomplete(target, LOCATION_FIELD, "İstanbul, TUR")

        self.assertFalse(committed)
        self.assertEqual(widget.selected, "", "a typed city is not a selected one")

    def test_a_long_address_assigns_its_head_and_types_only_the_tail(self) -> None:
        rows = ["Barbaros Bulvari 145, Besiktas, Istanbul, TUR"]
        widget = FakeWidget(rows)
        target = FakeLocator(widget)
        engine = engine_for(widget, target)

        committed = engine._commit_text_autocomplete(
            target, LOCATION_FIELD, "Barbaros Bulvari 145, Besiktas, Istanbul, TUR"
        )

        self.assertTrue(committed)
        self.assertLessEqual(
            widget.keystrokes, FormEngine.AUTOCOMPLETE_TAIL_KEYS,
            "a 45-character address should not cost 45 key events",
        )
        self.assertGreater(widget.queries, 0, "the widget was never asked to search")

    def test_a_half_typed_city_is_restored_instead_of_left_behind(self) -> None:
        widget = FakeWidget(ISTANBUL_ROWS)
        target = FakeLocator(widget, types_at_most=4)   # keystrokes die mid-word
        engine = engine_for(widget, target)

        typed = engine._type_search_term(target, LOCATION_FIELD, "İstanbul, TUR")

        self.assertFalse(typed)
        self.assertEqual(widget.value, "İstanbul, TUR", "a truncated city was left in the box")


if __name__ == "__main__":
    unittest.main()
