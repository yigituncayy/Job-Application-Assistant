"""InRecruiting's birthday box, and the two things it proved.

The captured run (``data/external_debug/local/*_4464492925_manual_*.html``)
stopped with ``! Data di nascita: alan atlandi (alan dolu/secili gorunmedi)``.
The control is a bootstrap-datepicker configured ``dd-mm-yyyy`` that writes its
mask in Italian:

    <input class="form-control datepicker" placeholder="Data di nascita (gg-mm-aaaa)">

Nothing in the engine read that mask, so the day-first fallback produced
``15/01/2000``. Measured live on the open tab: the widget holds ``15-01-2000``,
so the written string never matched what verification read back.

The same page also asked for ``Numero di cellulare`` and ``Cap residenza`` --
the phone and the postal code, in words the profile matcher did not know, so
two facts the profile already holds went to the AI cascade instead.

    .venv/Scripts/python.exe -m unittest tests.test_date_mask_and_italian_labels
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.external.local_engine.ai.form_agent_v2 import classify_intent  # noqa: E402
from app.external.local_engine.form_engine.common import date_mask  # noqa: E402
from app.external.local_engine.form_engine.writing import FieldWriterMixin  # noqa: E402

ITALIAN_PLACEHOLDER = "Data di nascita (gg-mm-aaaa)"


class DateMaskTest(unittest.TestCase):
    def test_masks_are_read_in_the_page_s_own_language(self) -> None:
        self.assertEqual(date_mask(ITALIAN_PLACEHOLDER), ("dmy", "-"))
        self.assertEqual(date_mask("Date of Birth (MM/DD/YYYY)"), ("mdy", "/"))
        self.assertEqual(date_mask("Geburtsdatum tt.mm.jjjj"), ("dmy", "."))
        # jj is the day in French and the year in German; the year token is
        # what tells them apart.
        self.assertEqual(date_mask("jj/mm/aaaa"), ("dmy", "/"))
        self.assertEqual(date_mask("yyyy-mm-dd"), ("ymd", "-"))

    def test_text_without_a_mask_stays_unread(self) -> None:
        self.assertIsNone(date_mask("Data di nascita"))
        self.assertIsNone(date_mask("mm/yyyy"))
        self.assertIsNone(date_mask(""))

    def test_separator_follows_the_control(self) -> None:
        normalize = FieldWriterMixin._normalize_date
        self.assertEqual(
            normalize("2000-01-15", "text", placeholder=ITALIAN_PLACEHOLDER),
            "15-01-2000",
        )
        # An already day-first value keeps its ORDER and only changes
        # separator: re-parsing 01/09/2000 has no safe guess.
        self.assertEqual(
            normalize("15/01/2000", "text", placeholder=ITALIAN_PLACEHOLDER),
            "15-01-2000",
        )
        # The browser's own date input is the one control owed ISO.
        self.assertEqual(
            normalize("2000-01-15", "date", placeholder=ITALIAN_PLACEHOLDER),
            "2000-01-15",
        )


class ItalianProfileLabelTest(unittest.TestCase):
    def test_profile_facts_are_recognised_in_italian(self) -> None:
        self.assertEqual(classify_intent("Numero di cellulare", ""), "PROFILE_PHONE")
        self.assertEqual(classify_intent("Cap residenza", ""), "PROFILE_POSTAL_CODE")
        self.assertEqual(classify_intent("Codice postale", ""), "PROFILE_POSTAL_CODE")

    def test_a_similar_english_word_is_not_a_postal_code(self) -> None:
        self.assertNotEqual(classify_intent("Capacity", ""), "PROFILE_POSTAL_CODE")
        self.assertNotEqual(
            classify_intent("What is your capacity?", ""), "PROFILE_POSTAL_CODE"
        )


if __name__ == "__main__":
    unittest.main()
