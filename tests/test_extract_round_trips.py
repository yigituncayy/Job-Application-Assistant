from __future__ import annotations

"""Regression test for the round trips an extraction spends on nothing.

`tools/logs.py slow` reported `dom.extract_fields.browser` at 30 ms average
while the wall clock after each of those records averaged 1.5 s across 189
gaps in the last twelve runs -- 283 s, the single biggest machine cost in the
external engine.

The unmeasured half was `_extract_shadow_fields`, which asked Playwright three
separate questions about EVERY control on the page (are you inside an open
shadow root, are you visible, what is your key) only to be told "no" for all
of them. Pages with no shadow DOM are nearly all of them, and
`extract_fields` is called from 37 places.

This pins the triage at one round trip regardless of how many controls the
page has, and pins the behaviour it replaced: the same controls are still
found, and the same ones are still skipped.
"""

import pytest

from app.external.local_engine.form_engine import FormEngine


class _Locator:
    """Counts every crossing into 'the browser'."""

    def __init__(self, page, rows, selector):
        self._page = page
        self._rows = rows
        self._selector = selector
        self.first = self

    def count(self):
        self._page.round_trips += 1
        return len(self._rows)

    def evaluate_all(self, script):
        self._page.round_trips += 1
        self._page.evaluate_all_calls += 1
        if "data-eaa-field" in script and "getRootNode" not in script:
            return [r["key"] for r in self._rows]
        return [
            (r["key"] if r["shadow"] and r["visible"] else None)
            for r in self._rows
        ]

    def nth(self, index):
        self._page.nth_calls += 1
        return _Element(self._page, self._rows[index])


class _Element:
    def __init__(self, page, row):
        self._page = page
        self._row = row

    def evaluate(self, script, *args):
        self._page.round_trips += 1
        return {}

    def bounding_box(self):
        self._page.round_trips += 1
        return {"y": 10.0}


class _Page:
    url = "https://careers.example.com/apply"

    def __init__(self, rows):
        self._rows = rows
        self.round_trips = 0
        self.nth_calls = 0
        self.evaluate_all_calls = 0

    def locator(self, selector):
        if selector.startswith('[data-eaa-field^="s"]'):
            return _Locator(self, [r for r in self._rows if r["key"].startswith("s")], selector)
        return _Locator(self, self._rows, selector)


def _engine(rows):
    engine = FormEngine.__new__(FormEngine)
    page = _Page(rows)
    engine._scope = page
    engine.page = page
    engine._shadow_field_cache = []
    engine._shadow_field_cache_url = ""
    engine._shadow_field_cache_control_count = -1
    engine._shadow_field_cache_hits = 0
    return engine, page


def _row(key="", shadow=False, visible=True):
    return {"key": key, "shadow": shadow, "visible": visible}


def test_a_page_without_shadow_dom_costs_a_constant_number_of_round_trips():
    """40 controls used to cost 120 crossings; now the count does not move."""
    small, small_page = _engine([_row() for _ in range(4)])
    big, big_page = _engine([_row() for _ in range(120)])

    assert small._extract_shadow_fields() == []
    assert big._extract_shadow_fields() == []

    assert big_page.round_trips == small_page.round_trips
    assert big_page.nth_calls == 0, "no per-control crossing may survive"
    assert big_page.round_trips <= 4


def test_only_visible_open_shadow_controls_are_examined():
    rows = [
        _row(),                                   # ordinary control
        _row(shadow=True, visible=False),         # hidden inside a shadow root
        _row(shadow=True),                        # the one that counts
        _row(key="e7"),                           # already tagged by the main pass
    ]
    engine, page = _engine(rows)
    engine._extract_shadow_fields()
    assert page.nth_calls == 1


def test_an_e_key_from_the_main_extractor_is_still_skipped():
    """The ordinary DOM pass already owns e* controls; re-adding them would
    put the same field in the ordered queue twice."""
    engine, page = _engine([_row(key="e3", shadow=True)])
    assert engine._extract_shadow_fields() == []
    assert page.nth_calls == 0


@pytest.mark.parametrize("visible", [True, False])
def test_visibility_matches_playwrights_own_rule(visible: bool):
    """A non-empty box that is not visibility:hidden -- the same definition
    `is_visible()` applied before this became one browser-side pass."""
    engine, page = _engine([_row(shadow=True, visible=visible)])
    engine._extract_shadow_fields()
    assert page.nth_calls == (1 if visible else 0)
