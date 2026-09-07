"""What the live ASUS/Jobvite form did to the engine, and what fixed it.

jobs.jobvite.com/asus/job/oN0DAfwK/apply, runs 20260907-2025 through -2030.
Three separate guards each stopped the run before a single question was
answered. Every case below is the shape the live page actually served.
"""

from __future__ import annotations

import unittest

from app.external.local_engine.form_engine import FormEngine
from app.external.local_engine.models import DetectedField

from test_location_autocomplete import FakeLocator, FakeWidget, engine_for


class _IdentityLocator:
    """Reports what the node on the page says about itself."""

    def __init__(self, dom_id: str, label: str) -> None:
        self._dom_id = dom_id
        self._label = label

    def evaluate(self, script: str, arg=None):
        return {"dom_id": self._dom_id, "label": self._label}


def _guard(field: DetectedField, *, dom_id: str, label: str) -> bool:
    engine = FormEngine.__new__(FormEngine)
    return engine._write_target_identity_ok(_IdentityLocator(dom_id, label), field)


class WriteTargetIdentityTests(unittest.TestCase):
    """The id is the identity; the engine's own label is not evidence."""

    def test_the_same_id_under_a_different_label_is_the_same_control(self) -> None:
        # Jobvite's consent step: <label for="jv-country-select"> reads
        # "Location of Residence and Language:", and the engine's label repair
        # named the control "Country" from its id. The guard read the DOM label
        # back, found no overlap with "Country", and called the engine's own
        # control foreign. Relocation re-found the same node, the comparison
        # failed identically, and the run stopped every single time on
        # "Alanin kimligi dogrulanamadi; yanlis kontrole yazilmadi."
        field = DetectedField(
            key="e0", fingerprint="jv-consent", kind="select", label="Country",
            options=["Turkey", "United States"], required=True,
            dom_id="jv-country-select",
        )
        self.assertTrue(
            _guard(field, dom_id="jv-country-select",
                   label="Location of Residence and Language:")
        )

    def test_a_different_id_is_still_a_different_control(self) -> None:
        # The case the guard exists for: Ashby's location picker collapsed and
        # the stamp landed on a legal certification box, which then received
        # "Istanbul".
        field = DetectedField(
            key="e0", fingerprint="ashby-state", kind="text",
            label="Province / State", required=True, dom_id="_systemfield_state",
        )
        self.assertFalse(
            _guard(field, dom_id="_systemfield_legal_name_certification",
                   label="By typing my legal name below, I certify...")
        )

    def test_a_control_with_no_id_still_falls_back_to_its_label(self) -> None:
        field = DetectedField(
            key="e0", fingerprint="no-id", kind="text",
            label="Province / State", required=True, dom_id="",
        )
        self.assertFalse(_guard(field, dom_id="", label="Salary expectation"))


class _CountingLocator(FakeLocator):
    """Counts the two costs: a fresh spelling, and an Enter into the form."""

    def __init__(self, widget: FakeWidget) -> None:
        super().__init__(widget)
        self.terms: list[str] = []
        self.enters = 0

    def press_sequentially(self, text: str, delay: int = 0) -> None:
        if len(text) > 1:
            # The nudge retypes a single character; a fresh SPELLING is what
            # the alias hunt costs, and what there is no point in trying twice
            # against a box that offers nothing.
            self.terms.append(text)
        super().press_sequentially(text, delay=delay)

    def press(self, key: str) -> None:
        if key == "Enter":
            self.enters += 1
        super().press(key)


CITY_FIELD = DetectedField(
    key="e8",
    fingerprint="jobvite-city",
    kind="text",
    label="City",
    required=True,
)


class PlainCityBoxTests(unittest.TestCase):
    """A box that advertises nothing and offers nothing is answered by typing."""

    def test_a_bare_input_is_not_searched_five_ways(self) -> None:
        # Jobvite's City is <input type="text"> with no role, no
        # aria-autocomplete and no listbox anywhere near it. Because "city" is
        # in the searchable set, the engine typed Istanbul, waited 2.4s,
        # nudged, pressed Enter INTO A FORM WITH A SUBMIT BUTTON, waited again,
        # then repeated the whole thing for 'Istanbul' and two more spellings.
        # Twelve seconds and a stray Enter to learn what the first search knew.
        widget = FakeWidget(rows=[])
        target = _CountingLocator(widget)
        engine = engine_for(widget, target)

        committed = engine._commit_text_autocomplete(target, CITY_FIELD, "Istanbul")

        self.assertFalse(committed, "there was nothing to commit")
        self.assertEqual(
            len(target.terms), 1,
            f"one spelling is the whole budget; tried {target.terms}",
        )
        self.assertEqual(
            target.enters, 0,
            "Enter must not be pressed into a form whose control offers no list",
        )
        self.assertEqual(
            widget.value, "Istanbul",
            "the typed value is the answer and must survive",
        )


if __name__ == "__main__":
    unittest.main()
