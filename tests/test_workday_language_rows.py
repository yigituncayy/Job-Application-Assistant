"""Workday splits one language into five skill columns and a fluency tick.

dabella.wd108.myworkdayjobs.com, run 20260907-2108. None of the columns is
called "proficiency", so the deterministic resolver did not recognise them:
every one went to the model, twice (heavy then fast), and the model answered
"5 - Fluent" for German -- which the record grades A1 -- and ticked
"I am fluent in this language."

The option list below is the one the engine recorded from the live page.
"""

from __future__ import annotations

import unittest

from app.external.local_engine.form_engine import FormEngine
from app.external.local_engine.models import DetectedField

WORKDAY_SCALE = [
    "Select One", "1 - Beginner", "2 - Classroom Study",
    "3 - Intermediate", "4 - Advanced", "5 - Fluent",
]


def _select(label: str, options: list[str] | None = None, row: str = "") -> DetectedField:
    # Extraction distinguishes repeated labels by their occurrence, so every
    # row's controls carry their own fingerprint. The fixture does the same.
    tag = f"{row}-{label}" if row else label
    return DetectedField(
        key=tag.lower().replace(" ", "_"), fingerprint=f"fp-{tag}",
        kind="select", label=label, options=list(options or []), required=True,
    )


def _row(language: str) -> list[DetectedField]:
    """One Workday language row, in the order the page renders it."""
    return [
        _select("Language", [language], row=language),
        DetectedField(
            key=f"fluent-{language}", fingerprint=f"fp-fluent-{language}",
            kind="checkbox", label="I am fluent in this language.",
            options=["Yes", "No"], required=False,
        ),
        *(_select(skill, WORKDAY_SCALE, row=language) for skill in
          ("Comprehension", "Overall", "Reading", "Speaking", "Writing")),
    ]


def _engine() -> FormEngine:
    engine = FormEngine.__new__(FormEngine)
    # The record as config.json holds it: English C1, German A1.
    engine.profile_data = {"preferences": {
        "english_level": "Professional", "english_cefr_level": "C1",
        "german_level": "Conversational", "german_cefr_level": "A1",
    }}
    return engine


class WorkdayLanguageRowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = _engine()
        self.fields = _row("English") + _row("German")

    def _answer(self, index: int) -> str | None:
        return self.engine._repeatable_language_answer(
            self.fields, self.fields[index]
        )

    def test_every_column_is_answered_without_a_model_call(self) -> None:
        for index, field in enumerate(self.fields):
            with self.subTest(field=f"{index}:{field.label}"):
                self.assertIsNotNone(
                    self._answer(index),
                    f"{field.label} fell through to the model",
                )

    def test_english_is_placed_at_the_top_of_the_form_s_own_scale(self) -> None:
        for index in range(2, 7):          # the five English skill columns
            self.assertEqual(self._answer(index), "5 - Fluent")
        self.assertEqual(self._answer(1), "Yes", "C1 supports the fluency tick")

    def test_a1_german_is_never_rounded_up_to_fluent(self) -> None:
        # What the model said, five times over, on the live page.
        for index in range(9, 14):         # the five German skill columns
            self.assertEqual(self._answer(index), "1 - Beginner")
        self.assertEqual(
            self._answer(8), "No",
            "A1 is not a fluency claim the applicant has made",
        )

    def test_each_row_answers_for_its_own_language(self) -> None:
        self.assertEqual(self._answer(0), "English")
        self.assertEqual(self._answer(7), "German")


class SkillWordsOutsideALanguageRowTests(unittest.TestCase):
    """"Overall" and "Reading" are ordinary words on other forms."""

    def test_a_lone_skill_label_is_not_a_language_column(self) -> None:
        engine = _engine()
        stray = [_select("Overall", ["Poor", "Good", "Excellent"])]
        self.assertIsNone(engine._repeatable_language_answer(stray, stray[0]))


if __name__ == "__main__":
    unittest.main()
