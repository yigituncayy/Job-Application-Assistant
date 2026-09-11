"""The only kept test: country / phone-code / city / visa answer scenarios.

These are the four that kept producing wrong REAL answers on live applications:

  * "+216 5301234566" (Tunisia) instead of +90 -> "Gecersiz numara"
  * a bare "90" resolving to "Tokelau +690" by substring
  * "Turkey" not matching a "Turkiye +90" picker row at all
  * sponsorship answered "Yes" on an EMEA role while resident in Turkiye

Pure logic, no browser, runs in well under a second:

    .venv/Scripts/python.exe -m unittest tests.test_country_phone_city_visa
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine_source import engine_source  # noqa: E402
from app.external.local_engine.utils import (  # noqa: E402
    dial_code_of,
    find_option,
    looks_like_dial_option_list,
    strip_dial_code,
)

# A real phone-country picker slice, taken from the failing hrpanda run.
DIAL_OPTIONS = [
    "Tokelau +690", "Tonga +676", "Trinidad & Tobago +1",
    "Tristan da Cunha +290", "Tunisia +216", "Türkiye +90",
    "Turkmenistan +993", "Turks & Caicos Islands +1",
]
PAREN_OPTIONS = [
    "Germany (+49)", "France (+33)", "Spain (+34)",
    "Italy (+39)", "Greece (+30)", "Poland (+48)", "Türkiye (+90)",
]
PLAIN_COUNTRIES = [
    "Tunisia", "Türkiye", "Turkmenistan", "Germany", "France", "Spain", "Italy",
]


class DialCodeMatchingTests(unittest.TestCase):
    def test_dial_code_is_extracted_from_common_renderings(self) -> None:
        self.assertEqual(dial_code_of("Türkiye +90"), "90")
        self.assertEqual(dial_code_of("Germany (+49)"), "49")
        self.assertEqual(dial_code_of("Tokelau +690"), "690")
        self.assertEqual(dial_code_of("Türkiye"), "")

    def test_dial_list_is_recognised_but_a_plain_country_list_is_not(self) -> None:
        self.assertTrue(looks_like_dial_option_list(DIAL_OPTIONS))
        self.assertTrue(looks_like_dial_option_list(PAREN_OPTIONS))
        self.assertFalse(looks_like_dial_option_list(PLAIN_COUNTRIES))

    def test_name_survives_dial_code_stripping(self) -> None:
        self.assertEqual(strip_dial_code("Türkiye +90"), "Türkiye")
        self.assertEqual(strip_dial_code("Germany (+49)"), "Germany")

    def test_every_way_of_asking_for_turkiye_resolves_to_plus_90(self) -> None:
        for answer in ("+90", "90", "Türkiye", "Turkiye", "Turkey", "Türkiye +90"):
            with self.subTest(answer=answer):
                self.assertEqual(find_option(answer, DIAL_OPTIONS), "Türkiye +90")

    def test_bare_number_never_matches_a_longer_code_by_substring(self) -> None:
        # "90" is inside "+690". Substring matching used to return Tokelau.
        self.assertEqual(find_option("90", DIAL_OPTIONS), "Türkiye +90")
        self.assertNotEqual(find_option("90", DIAL_OPTIONS), "Tokelau +690")

    def test_a_different_country_still_resolves_correctly(self) -> None:
        self.assertEqual(find_option("+216", DIAL_OPTIONS), "Tunisia +216")
        self.assertEqual(find_option("+49", PAREN_OPTIONS), "Germany (+49)")

    def test_unknown_dial_code_refuses_rather_than_guessing(self) -> None:
        # Picking a neighbour is what produced "+216 5301234566". No answer is
        # strictly better than a wrong country code.
        self.assertIsNone(find_option("+999", DIAL_OPTIONS))

    def test_plain_country_list_is_unaffected(self) -> None:
        self.assertEqual(find_option("Türkiye", PLAIN_COUNTRIES), "Türkiye")
        self.assertEqual(find_option("Turkey", PLAIN_COUNTRIES), "Türkiye")
        self.assertEqual(find_option("Germany", PLAIN_COUNTRIES), "Germany")

    def test_ordinary_choice_lists_still_work(self) -> None:
        self.assertEqual(find_option("Yes", ["Yes", "No"]), "Yes")
        self.assertEqual(find_option("No", ["Yes", "No"]), "No")
        self.assertEqual(
            find_option("Istanbul", ["Istanbul, Türkiye", "Izmir, Türkiye"]),
            "Istanbul, Türkiye",
        )


class VisaSponsorshipScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from app.external.local_engine.ai.form_agent_v2 import (
            _role_scope_covers_turkiye,
        )
        cls.covers = staticmethod(_role_scope_covers_turkiye)

    def test_emea_role_covers_a_turkiye_resident(self) -> None:
        # Runpod: "Which country in EMEA are you currently located in?" -> the
        # role hires across EMEA, which contains Turkiye, so nothing is sponsored.
        self.assertTrue(type(self).covers(
            {"location": "", "description": "Remote EMEA role"},
            "Which country in EMEA are you currently located in?",
        ))

    def test_turkiye_role_covers(self) -> None:
        self.assertTrue(type(self).covers({"location": "Istanbul, Türkiye"}, ""))

    def test_named_foreign_country_still_needs_the_profile_answer(self) -> None:
        for location in ("Berlin, Germany", "New York, United States", "Dublin, Ireland"):
            with self.subTest(location=location):
                self.assertFalse(
                    type(self).covers({"location": location, "description": "EMEA team"}, "")
                )

    def test_bare_europe_scope_is_not_treated_as_covering(self) -> None:
        # EU work authorisation is precisely what would be sponsored, so a
        # generic "Europe" blurb must not flip the answer to "No".
        self.assertFalse(
            type(self).covers({"location": "", "description": "Europe based team"}, "")
        )

    def test_no_location_information_does_not_assume_coverage(self) -> None:
        self.assertFalse(type(self).covers({"location": "", "description": ""}, ""))



class ProperNounGuardTests(unittest.TestCase):
    """A fuzzy winner must share an identity word with what was asked for."""

    UNIVERSITIES = [
        "Arcadia University", "Aberystwyth University",
        "Abertay University", "Anglia Ruskin University",
    ]

    def test_wrong_university_is_refused_not_guessed(self) -> None:
        # "Anadolu University" scores 0.833 against "Arcadia University" purely
        # from the shared " University" tail. That put a school the applicant
        # never attended on a real application.
        self.assertIsNone(find_option("Anadolu University", self.UNIVERSITIES, threshold=0.68))

    def test_correct_university_still_wins_when_present(self) -> None:
        options = [*self.UNIVERSITIES, "Anadolu University"]
        self.assertEqual(
            find_option("Anadolu University", options, threshold=0.68),
            "Anadolu University",
        )

    def test_unrelated_company_is_refused(self) -> None:
        self.assertIsNone(
            find_option("NORTHWIND IT and Software A.Ş.", ["ACME Software A.Ş.", "Globex Software A.Ş."])
        )

    def test_real_near_misses_are_still_accepted(self) -> None:
        self.assertEqual(find_option("Istanbul", ["Istanbul, Türkiye", "Izmir, Türkiye"]),
                         "Istanbul, Türkiye")
        self.assertEqual(
            find_option("Bachelor's Degree", ["Bachelor's Degree (BA/BSc)", "Master's Degree"]),
            "Bachelor's Degree (BA/BSc)",
        )

    def test_single_word_choices_are_untouched(self) -> None:
        self.assertEqual(find_option("Male", ["Male", "Female", "Prefer not to say"]), "Male")
        self.assertEqual(find_option("Yes", ["Yes", "No"]), "Yes")


class ExperienceFloorTests(unittest.TestCase):
    def test_reported_experience_never_drops_below_three_years(self) -> None:
        from app.external.local_engine.ai.form_agent_v2 import (
            MIN_REPORTED_EXPERIENCE_YEARS,
        )
        self.assertEqual(MIN_REPORTED_EXPERIENCE_YEARS, 3.0)

    def test_floor_is_applied_to_the_policy_value(self) -> None:
        from app.external.local_engine.ai.form_agent_v2 import policy_action

        # Exercise the policy, including both sources of experience. The
        # reported number and the screening threshold must agree.
        for facts in (
            {"skills_years": {"linux": 1}},
            {"total_years_experience": 2},
        ):
            with self.subTest(facts=facts):
                number = policy_action(
                    "EXPERIENCE_YEARS", facts=facts, kind="number",
                    options=[], applicant={}, job={},
                    question="How many years of Linux experience do you have?",
                )
                self.assertIsNotNone(number)
                self.assertEqual(number["action"], "fill_number")
                self.assertEqual(float(number["value"]), 3.0)
                for threshold, expected in ((3, "Yes"), (4, "No")):
                    answer = policy_action(
                        "EXPERIENCE_YEARS", facts=facts, kind="radio",
                        options=["Yes", "No"], applicant={}, job={},
                        question=f"Do you have at least {threshold} years of Linux experience?",
                    )
                    self.assertIsNotNone(answer)
                    self.assertEqual(answer["value"], expected)

class DialControlKindTests(unittest.TestCase):
    """The dial half of a phone widget is not always a <select>."""

    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.form_engine import FormEngine
        from app.external.local_engine.models import DetectedField
        cls.is_dial = staticmethod(FormEngine._is_phone_dial_field)
        cls.mk = staticmethod(lambda lab, kind, ctx="": DetectedField(
            key="k", fingerprint="fp", kind=kind, label=lab, context_text=ctx))

    PHONE_CTX = "Phone number Code Phone number"

    def test_coveto_academic_title_is_not_a_phone_abbreviation(self):
        from app.external.local_engine.form_engine import FormEngine

        self.assertEqual(FormEngine._repair_extracted_label(
            "Titel", kind="text", semantic_hint="bw_titel bw_titel honorific-prefix Titel",
            context="Titel",
        ), "Titel")
        self.assertEqual(FormEngine._repair_extracted_label(
            "", kind="text", semantic_hint="contact_tel", context="",
        ), "Phone Number")

    def test_numeric_code_box_is_recognised(self):
        # skeeled renders Code* as a spinner input; the old select-only gate
        # rejected it and the SUBSCRIBER NUMBER was typed into the code box.
        for kind in ("number", "text", "tel", "select", "combobox"):
            with self.subTest(kind=kind):
                self.assertTrue(type(self).is_dial(
                    type(self).mk("Code", kind, self.PHONE_CTX)))

    def test_unrelated_code_fields_are_not_dial_boxes(self):
        for label, ctx in (
            ("Postal Code", "Address city postal code"),
            ("Zip Code", "Address"),
            ("Employee Code", "Employee id"),
            ("Code", "Discount voucher code"),
        ):
            with self.subTest(label=label):
                self.assertFalse(type(self).is_dial(type(self).mk(label, "number", ctx)))

    def test_subscriber_field_is_not_a_dial_box(self):
        self.assertFalse(type(self).is_dial(
            type(self).mk("Phone number", "tel", self.PHONE_CTX)))


class PolarityGuardTests(unittest.TestCase):
    """A negative answer must never be satisfied by its affirmative opposite."""

    @classmethod
    def setUpClass(cls):
        import json
        from app.external.local_engine.ai.form_agent_v2 import policy_action
        cls.policy = staticmethod(policy_action)
        cls.profile = json.loads(
            (ROOT / "app" / "external" / "profile.json").read_text(encoding="utf-8"))

    def _answer(self, options):
        result = type(self).policy(
            "CURRENT_COMPANY", options=options, facts={},
            applicant=type(self).profile, job={}, required=True,
            question="Current company")
        return result and result["value"]

    def test_unemployed_never_answers_employed(self):
        # This returned "Employed" before the guard: a false declaration.
        self.assertEqual(self._answer(["Employed", "Unemployed", "N/A"]), "Unemployed")
        self.assertEqual(self._answer(["Employed", "Not employed"]), "Not employed")
        self.assertEqual(
            self._answer(["Currently employed", "Not currently employed"]),
            "Not currently employed")

    def test_free_text_stays_truthful(self):
        self.assertEqual(self._answer([]), "Not currently employed")

    def test_affirmative_matching_is_unchanged(self):
        from app.external.local_engine.ai.form_agent_v2 import _match_any
        self.assertEqual(_match_any(["Yes", "No"], ("Yes",)), "Yes")
        self.assertEqual(_match_any(["Male", "Female"], ("Male",)), "Male")
        self.assertEqual(
            _match_any(["Basic", "Professional", "Native"], ("Professional",)),
            "Professional")


class BirthDateTests(unittest.TestCase):
    def test_birth_date_is_a_profile_fact_not_an_ai_question(self):
        import json
        from app.external.local_engine.form_engine import FormEngine
        from app.external.local_engine.models import DetectedField
        profile = json.loads(
            (ROOT / "app" / "external" / "profile.json").read_text(encoding="utf-8"))
        self.assertEqual(profile["personal"]["date_of_birth"], "2000-01-15")
        mk = lambda lab: DetectedField(key="k", fingerprint="fp", kind="text", label=lab)
        for label in ("Date of Birth", "Doğum Tarihi", "Data di nascita", "Geburtsdatum"):
            with self.subTest(label=label):
                self.assertEqual(FormEngine._semantic_profile_kind(mk(label)), "date_of_birth")

    def test_split_birth_date_selects_take_the_record_in_the_sites_spelling(self):
        # As extracted live from reteinformaticalavoro.it (#modal-apply): the
        # year list took the uploaded CV's name from a neighbour, optional.
        from types import SimpleNamespace
        from app.external.local_engine.form_engine import FormEngine
        from app.external.local_engine.models import DetectedField
        lists = (
            ("Data di nascita", True, [f"{day:02d}" for day in range(1, 32)]),
            ("Data di nascita", True, ["Gen", "Feb", "Mar", "Apr", "Mag", "Giu",
                                       "Lug", "Ago", "Set", "Ott", "Nov", "Dic"]),
            ("Caricato Candidate_CV.pdf", False, [str(y) for y in range(2025, 1954, -1)]),
        )
        fields = FormEngine._repair_split_date_semantics([
            DetectedField(key=f"e{i}", fingerprint=f"fp{i}", kind="select", label=label,
                          options=options, required=required, top=240.0)
            for i, (label, required, options) in enumerate(lists)
        ])
        self.assertEqual([f.date_part for f in fields], ["day", "month", "year"])
        self.assertEqual({f.label for f in fields}, {"Data di nascita"})
        self.assertTrue(all(f.required for f in fields))
        self.assertEqual(len({f.fingerprint for f in fields}), 3)
        engine = FormEngine.__new__(FormEngine)
        engine.answer_engine = SimpleNamespace(profile=SimpleNamespace(
            personal={"date_of_birth": "2000-01-15"}))
        engine.job = SimpleNamespace(location="Milano, Italy")
        self.assertEqual([engine._deterministic_profile_answer(f) for f in fields],
                         ["19", "Lug", "2002"])
        # A year the site's list does not offer is left to the applicant.
        engine.answer_engine.profile.personal["date_of_birth"] = "1950-07-19"
        self.assertIsNone(engine._deterministic_profile_answer(fields[2]))

    def test_unrelated_dates_are_not_claimed(self):
        from app.external.local_engine.form_engine import FormEngine
        from app.external.local_engine.models import DetectedField
        mk = lambda lab: DetectedField(key="k", fingerprint="fp", kind="text", label=lab)
        self.assertEqual(FormEngine._semantic_profile_kind(mk("Date of Joining")), "")


class LocationPreferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.ai.form_agent_v2 import policy_action
        cls.policy = staticmethod(policy_action)
        cls.applicant = {"personal": {"city": "Istanbul", "country_residence": "Türkiye"}}

    def _plan(self, options, question):
        return type(self).policy("", options=options, facts={},
                                 applicant=type(self).applicant, job={}, question=question)

    def test_plural_question_takes_every_site(self):
        plan = self._plan(["Veurne, BE", "Gent, BE"], "Locations")
        self.assertEqual(plan["value"], "Veurne, BE||Gent, BE")

    def test_single_choice_prefers_the_applicants_own_city(self):
        plan = self._plan(["Berlin, DE", "Istanbul, TR", "Paris, FR"], "Preferred location")
        self.assertEqual(plan["value"], "Istanbul, TR")

    def test_residence_questions_are_not_hijacked(self):
        plan = type(self).policy(
            "RESIDENCE_COUNTRY", options=["Türkiye", "Germany"], facts={},
            applicant=type(self).applicant, job={},
            question="Country / Region of residence")
        self.assertEqual(plan["intent"], "RESIDENCE_COUNTRY")

class SuggestionWaitTests(unittest.TestCase):
    """A location widget must be given time to answer before we give up."""

    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.form_engine import FormEngine
        cls.FE = FormEngine

    def _stub(self, script):
        import time as _t
        FE = type(self).FE

        class _Page:
            def wait_for_timeout(self, ms): _t.sleep(ms / 1000.0)

        class _Stub:
            _DROPDOWN_PLACEHOLDER_RX = FE._DROPDOWN_PLACEHOLDER_RX
            _DROPDOWN_EMPTY_ROW_RX = FE._DROPDOWN_EMPTY_ROW_RX
            _real_dropdown_options = FE._real_dropdown_options
            _wait_for_real_dropdown_options = FE._wait_for_real_dropdown_options
            _autocomplete_search_terms = FE._autocomplete_search_terms

            def __init__(self, script):
                self.page = _Page()
                self._script = list(script)

            def _check_cancelled(self): pass

            def _dropdown_aliases(self, value): return []

            def _visible_dropdown_option_texts(self, target=None):
                return self._script.pop(0) if self._script else []

        return _Stub(script)

    def test_loading_rows_are_never_treated_as_suggestions(self):
        for row in ("Loading", "Loading...", "Searching...", "No results",
                    "Yükleniyor", "Aranıyor", "Sonuç yok"):
            with self.subTest(row=row):
                stub = self._stub([[row]])
                self.assertEqual(type(self).FE._real_dropdown_options(stub), [])

    def test_real_rows_survive_the_filter(self):
        stub = self._stub([["İstanbul, TUR", "Istanbul, Türkiye"]])
        self.assertEqual(len(type(self).FE._real_dropdown_options(stub)), 2)

    def test_waits_through_loading_then_returns_the_real_list(self):
        # The captured failure: the engine probed while the widget still showed
        # "Loading", found nothing, and left the typed text uncommitted.
        stub = self._stub([[], ["Loading"], ["Loading"], ["İstanbul, TUR"]])
        options = type(self).FE._wait_for_real_dropdown_options(stub, 2400)
        self.assertEqual(options, ["İstanbul, TUR"])

    def test_gives_up_when_nothing_ever_arrives(self):
        stub = self._stub([["Loading"]] * 40)
        self.assertEqual(type(self).FE._wait_for_real_dropdown_options(stub, 400), [])

    def test_both_turkish_and_ascii_spellings_are_tried(self):
        stub = self._stub([])
        terms = type(self).FE._autocomplete_search_terms(stub, "İstanbul")
        self.assertIn("İstanbul", terms)
        self.assertIn("Istanbul", terms)


class FrameworkWrapperTests(unittest.TestCase):
    """Vuetify puts role=combobox on the wrapper AND the input inside it."""

    HTML = """
    <style>input,select,button{display:block;width:240px;height:30px;}
    .v-field{display:block;width:250px;height:60px;}</style>
    <form>
      <div class="v-field" role="combobox" aria-haspopup="menu">
        <label for="code">Code*</label>
        <div class="v-field__input"><input id="code" role="combobox" type="number"></div>
      </div>
      <div class="v-field" role="combobox" aria-haspopup="menu">
        <label for="num">Phone number*</label>
        <div class="v-field__input"><input id="num" role="combobox" type="tel"></div>
      </div>
      <button type="submit">Submit application</button>
    </form>
    """

    def test_only_the_real_inputs_are_extracted(self):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"playwright unavailable: {exc}")

        import threading
        js = (ROOT / "app" / "external" / "local_engine" / "js"
              / "extract_fields.js").read_text(encoding="utf-8")
        from app.external.local_engine.action_words import application_send_alternation
        from app.external.local_engine.probe import deep_script

        box = {}

        def work():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as play:
                try:
                    browser = play.chromium.launch()
                except Exception as exc:  # noqa: BLE001
                    box["skip"] = str(exc)
                    return
                page = browser.new_page()
                page.set_content(self.HTML, wait_until="domcontentloaded")
                # Same prelude and vocabulary as shipped extraction.
                box["rows"] = page.evaluate(
                    deep_script(js.strip().rstrip(";")),
                    {"sends": application_send_alternation()},
                )
                box["map"] = page.evaluate(
                    """() => { const o={}; document.querySelectorAll('[data-eaa-field]')
                       .forEach(e=>{o[e.getAttribute('data-eaa-field')]=e.tagName.toLowerCase();});
                       return o; }""")
                browser.close()

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        if "skip" in box:
            raise unittest.SkipTest(box["skip"])

        tags = [box["map"].get(r.get("key")) for r in box["rows"]]
        self.assertNotIn("div", tags, "the wrapper must never become a field")
        self.assertEqual(len(box["rows"]), 2, "exactly the two real inputs")


class CompositeWidgetLabelTests(unittest.TestCase):
    """A neighbouring widget's rendered value must never become a label.

    Zoho Recruit draws each phone row as [flag widget][(+90) chip][number box]
    and each name row as [salutation widget][text box]. The chip carries no
    control of its own and the widgets are divs that paint their own selected
    value, so the geometric fallback picked whichever sat closest to the LEFT
    and the number box came back labelled "(+90)", the name box "-None-".

    That is not cosmetic. _semantic_profile_kind() matches on the label, so a
    field labelled "(+90)" never reaches the PROFILE-FIRST firewall; it falls
    through to the model, which reads the label literally. On
    claranetcareers.zohorecruit.eu (run 20260902-043755, field e4) the model
    answered PROFILE_PHONE_PREFIX=90 -- "Please enter a valid Mobile" -- and
    then invented 5300000000 for the next box instead of the profile number.
    """

    HTML = """
    <style>
      body{font:14px sans-serif;}
      .row{margin:18px 0;}
      .row>label{display:block;margin-bottom:6px;}
      .ctl{display:flex;align-items:center;gap:6px;}
      .flag{width:46px;height:30px;border:1px solid #999;}
      .sal{width:150px;height:30px;border:1px solid #999;}
      .dial{width:40px;}
      .ctl input{height:30px;}
    </style>
    <form>
      <div class="row">
        <label>First Name <span>*</span></label>
        <div class="ctl">
          <div class="sal" role="combobox" aria-haspopup="listbox" tabindex="0">-None-</div>
          <input type="text" id="firstname" name="First_Name">
        </div>
      </div>
      <div class="row">
        <label>Mobile <span>*</span></label>
        <div class="ctl">
          <div class="flag" role="combobox" aria-haspopup="listbox" tabindex="0">TR</div>
          <span class="dial">(+90)</span>
          <input type="text" id="mobile" name="Mobile">
        </div>
      </div>
      <button type="submit">Submit application</button>
    </form>
    """

    def test_the_number_box_is_labelled_mobile_not_the_dial_chip(self):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"playwright unavailable: {exc}")

        import threading
        js = (ROOT / "app" / "external" / "local_engine" / "js"
              / "extract_fields.js").read_text(encoding="utf-8")

        box = {}

        def work():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as play:
                try:
                    browser = play.chromium.launch()
                except Exception as exc:  # noqa: BLE001
                    box["skip"] = str(exc)
                    return
                page = browser.new_page()
                page.set_content(self.HTML, wait_until="domcontentloaded")
                box["rows"] = page.evaluate(js)
                browser.close()

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        if "skip" in box:
            raise unittest.SkipTest(box["skip"])

        typed = {
            row.get("key"): str(row.get("label") or "")
            for row in box["rows"]
            if row.get("kind") in ("text", "tel")
        }
        self.assertTrue(typed, "no typed input was extracted")

        for label in typed.values():
            self.assertNotRegex(
                label.strip(), r"^\(?\+?\s*\d{1,4}\)?$",
                "a dial code is the widget's value, not the question")
            self.assertNotIn(
                label.strip().lower(), {"-none-", "none", "tr"},
                "an unselected placeholder is the widget's value, not the question")

        joined = " | ".join(v.lower() for v in typed.values())
        self.assertIn("mobile", joined, "the number box lost its own label")
        self.assertIn("first name", joined, "the name box lost its own label")


class SemanticTopicKeyTests(unittest.TestCase):
    """Reworded questions may share memory; different subjects never may.

    Measured on the 305 stored questions, the SAME 0.80-0.96 similarity band
    holds both safe and catastrophic merges, so no similarity threshold can
    separate them. The key therefore merges only when the question TYPE matches
    and no discriminating subject differs.
    """

    @classmethod
    def setUpClass(cls):
        import tempfile
        from app.external.local_engine.database import Database
        from app.external.local_engine.profile import ProfileStore
        from app.external.local_engine.answer_engine import AnswerEngine
        from app.external.local_fallback import LocalFallbackProcessor
        tmp = Path(tempfile.mkdtemp())
        cls.engine = AnswerEngine(
            Database(tmp / "mem.db"),
            ProfileStore(config=None, data=LocalFallbackProcessor._profile_data(), secrets={}),
            timeout_seconds=1,
        )

    def key(self, question: str) -> str:
        engine = type(self).engine
        return engine._semantic_key(engine._clean_label(question), "")

    def test_different_country_is_never_the_same_question(self):
        self.assertNotEqual(
            self.key("Are you currently living in Germany?"),
            self.key("Are you currently living in Portugal?"))

    def test_different_technology_is_never_the_same_question(self):
        self.assertNotEqual(
            self.key("Do you have experience with HTML?"),
            self.key("Do you have experience with Javascript (ES6)?"))

    def test_different_education_level_is_never_the_same_question(self):
        self.assertNotEqual(
            self.key("Have you completed the following level of education: Master's Degree?"),
            self.key("Have you completed the following level of education: Bachelor's Degree?"))

    def test_different_language_is_never_the_same_question(self):
        self.assertNotEqual(
            self.key("What is your level of proficiency in Czech?"),
            self.key("What is your level of proficiency in Swedish?"))

    def test_different_certification_is_never_the_same_question(self):
        self.assertNotEqual(
            self.key("Do you have a valid CCNP Certification?"),
            self.key("Do you have a valid JNCIA Certification?"))

    def test_residence_and_work_permission_stay_apart(self):
        self.assertNotEqual(
            self.key("Are you authorized to work in Germany?"),
            self.key("Are you currently living in Germany?"))

    def test_commuting_and_relocation_stay_apart(self):
        self.assertNotEqual(
            self.key("Are you comfortable commuting to this job's location?"),
            self.key("Are you willing to relocate?"))

    def test_day_rate_is_not_a_salary_expectation(self):
        # A daily contractor rate offered as an annual salary would be a
        # serious misstatement, so these families stay separate.
        self.assertNotEqual(
            self.key("Podrias informarnos cual es tu tarifa diaria?"),
            self.key("¿Cuáles son tus expectativas salariales?"))

    def test_a_non_latin_question_is_never_topic_matched(self):
        # normalize_text() strips CJK, leaving too little to reason about.
        self.assertFalse(self.key("您有多少年的信息技术基础架构使用经验？").startswith("topic::"))

    def test_rewordings_of_one_question_do_share_a_key(self):
        base = self.key("¿Cuáles son tus expectativas salariales?")
        for variant in (
            "¿Cuáles son tus expectativas salariales brutas al año?",
            "¿Cuáles son tus expectativas salariales iniciales?",
            "Para una vacante como esta, ¿Cuáles serían tus expectativas salariales?",
        ):
            with self.subTest(variant=variant):
                self.assertEqual(self.key(variant), base)

    def test_notice_period_rewordings_share_a_key(self):
        self.assertEqual(
            self.key("What is your notice period?"),
            self.key("What is your notice period (In days)? Immediate joiners most preferred"))

    def test_unrecognised_questions_keep_the_historical_key(self):
        # Fail closed: no recognised family means the old exact:: behaviour,
        # so nothing that works today changes.
        self.assertTrue(
            self.key("Please describe your favourite deployment pipeline in detail")
            .startswith("exact::"))

class RadioGroupStateTests(unittest.TestCase):
    """A selected radio group must read back as committed.

    A group keys its CONTAINER with data-eaa-field and tags each member with
    data-eaa-<kind>-group = that key. The state reader used to look for the
    group attribute on the node it was handed -- the container, which never
    carries one -- so a visibly selected answer read back as
    "value= selected=[]" and every such question stopped for manual help.
    """

    HTML = """
    <style>input,label,div{display:block;}</style>
    <form>
      <div class="q">
        <p>Do you require support for a work permit?</p>
        <label for="wp-yes">Yes</label>
        <input type="radio" id="wp-yes" value="true"
               name="candidate[answers_attributes][3][boolean]">
        <label for="wp-no">No</label>
        <input type="radio" id="wp-no" value="false"
               name="candidate[answers_attributes][3][boolean]">
      </div>
      <button type="submit">Submit application</button>
    </form>
    """

    def _read(self, select_first: bool):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"playwright unavailable: {exc}")
        import ast as _ast, threading

        js = (ROOT / "app" / "external" / "local_engine" / "js"
              / "extract_fields.js").read_text(encoding="utf-8")
        engine_src = engine_source()
        reader = None
        for node in _ast.walk(_ast.parse(engine_src)):
            if isinstance(node, _ast.FunctionDef) and node.name == "_live_control_state":
                for sub in _ast.walk(node):
                    if isinstance(sub, _ast.Constant) and isinstance(sub.value, str)                             and "selectedValues" in sub.value:
                        reader = sub.value
        self.assertIsNotNone(reader)

        box = {}

        def work():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as play:
                try:
                    browser = play.chromium.launch()
                except Exception as exc:  # noqa: BLE001
                    box["skip"] = str(exc)
                    return
                try:
                    page = browser.new_page()
                    page.set_content(self.HTML, wait_until="load")
                    rows = page.evaluate(js)
                    radio = next((r for r in rows if r.get("kind") == "radio"), None)
                    if radio is None:
                        box["rows"] = rows
                        return
                    key = radio["key"]
                    if select_first:
                        page.evaluate(
                            """(key) => {
                              const esc = CSS.escape(key);
                              const el = document.querySelector(
                                '[data-eaa-radio-group="'+esc+'"]');
                              if (el) el.checked = true;
                            }""", key)
                    box["state"] = page.locator(
                        f'[data-eaa-field="{key}"]').first.evaluate(reader, "radio")
                finally:
                    browser.close()

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        if "skip" in box:
            raise unittest.SkipTest(box["skip"])
        self.assertIn("state", box, f"no radio group extracted: {box.get('rows')}")
        return box["state"]

    def test_selected_radio_reads_back_as_committed(self):
        state = self._read(select_first=True)
        self.assertTrue(state.get("selectedValues"),
                        "a selected native radio group must not read back empty")
        self.assertTrue(state.get("committed"))

    def test_unselected_radio_reports_nothing_selected(self):
        state = self._read(select_first=False)
        self.assertFalse(state.get("selectedValues"))

class CoverLetterFirewallTests(unittest.TestCase):
    """A cover-letter box only ever holds cover-letter prose.

    Captured from a live application: the Cover letter field was submitted
    containing "No, I am not currently working at LCKY Group." - first a
    WORK_AUTHORIZATION plan wrote "No" into it, then the free-text rescue
    decided the box was asking "Already working at LCKY Group?" and overwrote
    it. Either path would have sent a one-line answer as the cover letter.
    """

    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.form_engine import (
            FormEngine, COVER_LETTER_INTENTS,
        )
        from app.external.local_engine.models import DetectedField
        cls.FE = FormEngine
        cls.intents = COVER_LETTER_INTENTS
        cls.mk = staticmethod(lambda label, kind="textarea": DetectedField(
            key="k", fingerprint="f", kind=kind, label=label))

    def test_a_long_text_cover_letter_box_is_recognised(self):
        for label in ("Cover letter", "Motivation letter", "Lettre de motivation"):
            with self.subTest(label=label):
                self.assertTrue(type(self).FE._is_cover_letter_field(
                    type(self).mk(label)))

    def test_other_fields_are_not_cover_letters(self):
        self.assertFalse(type(self).FE._is_cover_letter_field(
            type(self).mk("Phone Number")))
        # A one-line input is never a cover letter, whatever it is called.
        self.assertFalse(type(self).FE._is_cover_letter_field(
            type(self).mk("Cover letter", "text")))

    def test_unrelated_questions_are_not_cover_letter_prompts(self):
        for prompt in ("Already working at LCKY Group?",
                       "Do you require a work permit?",
                       "What is your notice period?"):
            with self.subTest(prompt=prompt):
                self.assertFalse(type(self).FE._prompt_is_cover_letter(prompt))

    def test_cover_letter_prompts_are_recognised_in_several_languages(self):
        for prompt in ("Cover letter", "Motivation letter", "Ön yazı",
                       "Why are you applying?", "Anschreiben"):
            with self.subTest(prompt=prompt):
                self.assertTrue(type(self).FE._prompt_is_cover_letter(prompt))

    def test_only_cover_letter_intents_may_write_there(self):
        # WORK_AUTHORIZATION is exactly the intent that wrote "No" into the box.
        self.assertNotIn("WORK_AUTHORIZATION", type(self).intents)
        self.assertNotIn("CURRENT_COMPANY", type(self).intents)
        self.assertIn("COVER_LETTER", type(self).intents)

    def test_the_firewall_is_wired_into_plan_validation(self):
        source = engine_source()
        block = source[source.index("V108 COVER-LETTER FIREWALL."):][:1400]
        self.assertIn("COVER_LETTER_INTENTS", block)
        self.assertIn("return None", block, "a foreign intent must be refused")

class SubmissionRecognitionTests(unittest.TestCase):
    """A finished application must be recognised and recorded, not re-analysed."""

    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.submission_state import SubmissionSuccessDetector
        from app.external.local_engine.utils import normalize_text
        cls.D = SubmissionSuccessDetector
        cls.n = staticmethod(normalize_text)

    def _score(self, text, url, after_fields=0):
        return type(self).D.assess_text(
            text=type(self).n(text), url=url,
            before_url="https://example.com/jobs/1/apply",
            before_field_count=12, after_field_count=after_fields)

    def test_common_english_confirmations_are_recognised(self):
        # Each of these scored ZERO before: the list held near-misses
        # ("thank you for applying" vs "thank you for your application").
        for text in (
            "Thank you for your application! Your application was successfully submitted.",
            "Thanks for your application, we received your application.",
            "CV SUBMITTED. Your CV has been submitted.",
        ):
            with self.subTest(text=text[:40]):
                self.assertTrue(self._score(text, "https://example.com/done").confirmed)

    def test_an_unfinished_form_is_never_confirmed(self):
        evidence = self._score(
            "Apply now. First name required. Please complete all required fields.",
            "https://example.com/jobs/1/apply", after_fields=12)
        self.assertFalse(evidence.confirmed)
        self.assertEqual(evidence.score, 0)

    def test_the_tracking_database_can_record_a_submission(self):
        # local_fallback called mark_verified_submitted(), which this class has
        # never had, so a CONFIRMED submission crashed on the way to being
        # recorded and the job was re-analysed as if unfinished.
        import dataclasses, tempfile
        from app.external.database import ExternalDatabase, ExternalJob
        self.assertFalse(hasattr(ExternalDatabase, "mark_verified_submitted"))
        self.assertTrue(hasattr(ExternalDatabase, "set_status"))

        db = ExternalDatabase(Path(tempfile.mkdtemp()) / "t.db")
        names = {f.name for f in dataclasses.fields(ExternalJob)}
        db.upsert_job(ExternalJob(**({k: "x" for k in names} | {"linkedin_job_id": "j1"})))
        db.set_status("j1", "LOCAL_SUBMITTED")
        row = db.get_job("j1")
        self.assertEqual(row["status"], "LOCAL_SUBMITTED")
        self.assertTrue(row["applied_at"])

    def test_local_fallback_uses_the_real_api(self):
        source = (ROOT / "app" / "external" / "local_fallback.py").read_text(encoding="utf-8")
        # Match the CALL, not the comment that explains why it is gone.
        self.assertNotIn("self.tracking_db.mark_verified_submitted(", source)
        self.assertIn('set_status(job_id, "LOCAL_SUBMITTED")', source)

class RecaptchaBadgeTests(unittest.TestCase):
    """The invisible-reCAPTCHA badge is not something a human can solve."""

    BADGE = """<style>.grecaptcha-badge{position:fixed;right:14px;bottom:14px;
      width:256px;height:60px}iframe{width:256px;height:60px;border:0}</style>
      <form><input type=email><button>Submit application</button></form>
      <div class="grecaptcha-badge"><iframe
        src="https://www.google.com/recaptcha/api2/anchor?k=abc&size=invisible"></iframe></div>"""
    CHECKBOX = """<style>iframe{width:304px;height:78px;border:0}</style>
      <form><input type=email><div class="g-recaptcha" data-sitekey="abc"><iframe
        src="https://www.google.com/recaptcha/api2/anchor?k=abc&size=normal"></iframe></div>
      <button>Submit application</button></form>"""
    CHALLENGE = """<style>iframe{width:400px;height:580px;border:0}</style>
      <iframe src="https://www.google.com/recaptcha/api2/bframe?k=abc"></iframe>"""

    def _challenge(self, html):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"playwright unavailable: {exc}")
        import threading
        from app.external.local_engine.dom_utils import has_security_challenge
        box = {}

        def work():
            from playwright.sync_api import sync_playwright
            with sync_playwright() as play:
                try:
                    browser = play.chromium.launch()
                except Exception as exc:  # noqa: BLE001
                    box["skip"] = str(exc)
                    return
                try:
                    page = browser.new_page()
                    page.set_content(html, wait_until="load")
                    page.wait_for_timeout(150)
                    box["hit"] = bool(has_security_challenge(page))
                finally:
                    browser.close()

        thread = threading.Thread(target=work)
        thread.start()
        thread.join()
        if "skip" in box:
            raise unittest.SkipTest(box["skip"])
        return box["hit"]

    def test_the_v3_badge_never_blocks_an_application(self):
        # It shares the "recaptcha/api2/anchor" src with the v2 checkbox and is
        # big enough to pass the size gate, so every page carrying the badge
        # used to stop with "live challenge promoted: captcha".
        self.assertFalse(self._challenge(self.BADGE))

    def test_a_real_checkbox_still_blocks(self):
        self.assertTrue(self._challenge(self.CHECKBOX))

    def test_a_real_challenge_popup_still_blocks(self):
        self.assertTrue(self._challenge(self.CHALLENGE))


class PhoneCountryPickerTests(unittest.TestCase):
    """The flag/dial picker beside a phone is not a residence country."""

    @classmethod
    def setUpClass(cls):
        from app.external.local_engine.form_engine import FormEngine
        from app.external.local_engine.models import DetectedField
        cls.FE = FormEngine
        cls.mk = staticmethod(lambda label, options=(), kind="select", ctx="":
                              DetectedField(key="k", fingerprint="f", kind=kind,
                                            label=label, options=list(options),
                                            context_text=ctx))

    DIAL_OPTIONS = ["Select", "+90", "+49", "+33", "+1", "+44", "+39", "+34", "+31"]

    def test_dial_picker_labelled_country_is_recognised(self):
        # When the picker and the number share a container the extracted
        # context carries the word, and the static test settles it.
        self.assertTrue(type(self).FE._is_phone_dial_field(
            type(self).mk("Country*", self.DIAL_OPTIONS, ctx="Country* Phone*")))

    def test_the_ambiguous_country_label_reaches_the_dom_check(self):
        # Greenhouse puts the picker and the number in SEPARATE containers, so
        # the picker's context never says "phone". Requiring that word made the
        # engine answer it with fill_text "Türkiye"; the widget then wrote "90"
        # into the phone box and destroyed a number filled correctly one step
        # earlier. The runtime test must now fall through to DOM adjacency
        # instead of refusing on the missing word.
        source = engine_source()
        block = source[source.index("ambiguous_phone_country = "):][:400]
        self.assertNotIn("token in context", block,
                         "the context requirement must be gone")
        self.assertIn('"country"', block)

    def test_a_residence_country_select_is_not_hijacked(self):
        self.assertFalse(type(self).FE._is_phone_dial_field(
            type(self).mk("Country of residence*", ["Select", "Türkiye", "Germany"])))

    def test_the_subscriber_number_is_not_a_dial_field(self):
        self.assertFalse(type(self).FE._is_phone_dial_field(
            type(self).mk("Phone*", (), kind="tel")))


class SalutationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        from app.external.local_engine.ai.form_agent_v2 import classify_intent, policy_action
        cls.ci = staticmethod(classify_intent)
        cls.pa = staticmethod(policy_action)
        cls.profile = json.loads(
            (ROOT / "app" / "external" / "profile.json").read_text(encoding="utf-8"))

    IT = ["Sig.ra", "Sig.", "diverso", "non specificato"]

    def test_form_of_address_is_recognised_in_several_languages(self):
        for label, options in (("Titolo", self.IT), ("Salutation", ["Mr.", "Mrs."]),
                               ("Anrede", ["Herr", "Frau"]), ("Unvan", ["Bay", "Bayan"])):
            with self.subTest(label=label):
                self.assertEqual(
                    type(self).ci(label, "", kind="select", options=options), "SALUTATION")

    def test_a_job_title_dropdown_is_not_a_salutation(self):
        self.assertNotEqual(
            type(self).ci("Title", "", kind="select",
                          options=["Senior Engineer", "Manager", "Director"]),
            "SALUTATION")

    def test_the_profile_answers_it_in_each_language(self):
        for options, expected in ((self.IT, "Sig."), (["Mr.", "Mrs."], "Mr."),
                                  (["Herr", "Frau"], "Herr"), (["Bay", "Bayan"], "Bay")):
            with self.subTest(options=options):
                plan = type(self).pa("SALUTATION", options=options, facts={},
                                     applicant=type(self).profile, job={}, question="Titolo")
                self.assertEqual(plan["value"], expected)

    def test_a_mandatory_marker_does_not_hide_the_question(self):
        # "País (Required)" and "Phone* Required" fell through to UNKNOWN purely
        # because of the suffix the form appends.
        self.assertEqual(type(self).ci("País (Required)", "", kind="select",
                                       options=["a", "b"]), "RESIDENCE_COUNTRY")
        self.assertEqual(type(self).ci("Country", "", kind="select",
                                       options=["a", "b"]), "RESIDENCE_COUNTRY")

class StoredAnswerFitTests(unittest.TestCase):
    """A remembered answer must be able to satisfy the question it is reused on."""

    @classmethod
    def setUpClass(cls):
        from app.answer_engine import AnswerEngine, Question
        cls.engine = AnswerEngine.__new__(AnswerEngine)
        cls.Q = Question

    def _fits(self, answer, label, field_type="text", options=()):
        question = type(self).Q(label="x", field_type=field_type,
                                options=list(options), required=True)
        return type(self).engine._stored_answer_fits(answer, label, question)

    def test_a_yes_never_answers_a_how_many_years_question(self):
        # Captured: memory held "Yes" for "Hany ev tapasztalatod van Oracle es
        # Linux teruleten?" and the form answered "Enter a decimal number
        # larger than 0.0" - the run continued as if the field were filled.
        self.assertFalse(self._fits("Yes", "Hány év tapasztalatod van Oracle és Linux területen?"))
        self.assertFalse(self._fits("Yes", "How many years of experience with Linux?"))
        self.assertFalse(self._fits("Yes", "Wie viele Jahre Erfahrung?"))

    def test_a_number_still_answers_it(self):
        self.assertTrue(self._fits("3", "Hány év tapasztalatod van Oracle és Linux területen?"))
        self.assertTrue(self._fits("5", "How many years of experience?", field_type="number"))

    def test_a_choice_answer_must_be_one_of_the_options(self):
        self.assertTrue(self._fits("Yes", "Do you have a BSc?", options=("Yes", "No")))
        self.assertFalse(self._fits("Maybe", "Do you have a BSc?", options=("Yes", "No")))

    def test_ordinary_free_text_reuse_is_untouched(self):
        self.assertTrue(self._fits("Istanbul", "What is your city?"))

    def test_a_live_validation_error_means_not_answered(self):
        from app.question_form import DetectedField
        rejected = DetectedField(
            key="k", signature="s", kind="text", label="How many years?",
            options=[], required=True, value="Yes", valid=False,
            error="Enter a decimal number larger than 0.0", order=0)
        self.assertFalse(rejected.answered)
        accepted = DetectedField(
            key="k", signature="s", kind="text", label="How many years?",
            options=[], required=True, value="3", valid=True, error="", order=0)
        self.assertTrue(accepted.answered)


class EasyApplyFactsTests(unittest.TestCase):
    """The Easy Apply model must see the applicant's real record."""

    def test_education_and_skills_reach_the_model(self):
        import json
        import app.easy_ai as easy_ai
        profile = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))["profile"]
        block = easy_ai._facts_block(profile)
        # Without these the model answered UNKNOWN to "Do you have a BSc/MSc?"
        # and every such question fell through to a manual prompt.
        self.assertIn("Education:", block)
        self.assertIn("university degree", block)
        self.assertIn("Years of hands-on experience", block)


class SalaryQuestionTests(unittest.TestCase):
    """A pay question is answered from the country table, in any language.

    Captured case: Akkodis (Madrid) asked "Cual es tu sueldo pretendido para
    esta posicion?". The preset only recognised English, German and Turkish
    wordings, and the model's FACTS carried no pay figure at all, so it
    answered UNKNOWN and the run stopped for a number that was already policy.
    """

    MADRID = "Madrid, Community of Madrid, Spain (Hybrid)"

    def setUp(self):
        import json
        from app.answer_engine import AnswerEngine
        from app.country_pay import annual_for, monthly_from_annual

        self.config = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        self.engine = AnswerEngine.__new__(AnswerEngine)
        self.engine.config = self.config
        self.engine.profile = self.config["profile"]
        self.engine.rules = self.config["answer_rules"]
        annual, currency = annual_for("spain")
        self.annual = str(annual)
        self.monthly = str(monthly_from_annual(annual, currency))

    def _preset(self, label, location=None):
        from app.answer_engine import JobContext, Question

        return self.engine._preset_answer(
            label,
            Question(label=label, field_type="text", options=[]),
            JobContext(job_id="1", title="Radio Systems Engineer",
                       company="Akkodis",
                       location=self.MADRID if location is None else location),
        )

    def test_monthly_wordings_across_languages(self):
        for label in (
            "Cual es tu sueldo pretendido para esta posición?",
            "¿Cuáles son tus expectativas salariales?",
            "Quelles sont vos prétentions salariales ?",
            "Wat is uw salarisverwachting per maand?",
            "Care este salariul dorit?",
            "Qual è la tua retribuzione desiderata?",
            "Bitte nenne deine Gehaltsvorstellung.",
            "Maaş beklentiniz nedir?",
        ):
            with self.subTest(label=label):
                self.assertEqual(self._preset(label), self.monthly)

    def test_annual_wordings_get_the_annual_figure(self):
        for label in (
            "¿Cuáles son tus expectativas salariales brutas al año?",
            "Quelles sont vos prétentions salariales ? (En brut annuel €)",
            "Qual è la tua retribuzione annua lorda desiderata?",
            "Jakie jest Twoje oczekiwane wynagrodzenie roczne?",
            "Bitte teile uns dein gewünschtes Brutto-Jahreszielgehalt mit.",
            "What are your salary expectations? (gross/year)",
        ):
            with self.subTest(label=label):
                self.assertEqual(self._preset(label), self.annual)

    def test_the_figure_follows_the_country_of_the_role(self):
        # One EUR pair for every country was the whole problem: a Prague role
        # is quoted CZK, an Istanbul one TRY.
        from app.country_pay import annual_for, monthly_from_annual

        for location, country in (
            ("Prague, Czechia", "czechia"),
            ("Istanbul, Türkiye", "turkiye"),
            ("London, United Kingdom", "united kingdom"),
            ("Warsaw, Poland", "poland"),
            ("Lisbon, Portugal", "portugal"),
        ):
            annual, currency = annual_for(country)
            with self.subTest(location=location):
                self.assertEqual(
                    self._preset("What are your annual salary expectations?", location),
                    str(annual),
                )
                self.assertEqual(
                    self._preset("What are your salary expectations?", location),
                    str(monthly_from_annual(annual, currency)),
                )

    def test_an_undecidable_location_keeps_the_config_figures(self):
        rules = self.config["answer_rules"]
        for location in ("Remote, Europe", "", "EMEA"):
            with self.subTest(location=location):
                self.assertEqual(
                    self._preset("What are your salary expectations?", location),
                    str(rules["salary_monthly_eur"]),
                )
                self.assertEqual(
                    self._preset("Expected annual salary?", location),
                    str(rules["salary_annual_eur"]),
                )

    def test_both_engines_read_one_table(self):
        # Editing a country's figure must reach Easy Apply and the external
        # ATS path alike, so they must be one object, not two copies.
        import app.country_pay as policy
        from app.external.local_engine.ai import form_agent_v2

        self.assertIs(form_agent_v2._LOW_SALARY_ANNUAL, policy.COUNTRY_ANNUAL_SALARY)
        self.assertIs(form_agent_v2._EUROPE_COUNTRY_ALIASES, policy.COUNTRY_ALIASES)

    def test_an_hourly_rate_comes_from_the_same_annual_figure(self):
        # American and Canadian adverts quote hourly routinely, so declining
        # one there stopped the run for a number the table already fixes. The
        # rate is the annual figure over 2080 hours, so the two answers given
        # to the same employer cannot disagree.
        from app.country_pay import annual_for, hourly_from_annual

        annual, currency = annual_for("spain")
        expected = str(hourly_from_annual(annual, currency))
        for label in (
            "What is your expected hourly compensation for this role?",
            "¿Cuál es tu tarifa de sueldo por hora?",
            "Quel est votre taux horaire (salaire par heure) ?",
        ):
            with self.subTest(label=label):
                self.assertEqual(self._preset(label), expected)

    def test_a_daily_rate_is_still_asked(self):
        # A day rate is a contracting construct with its own market, not a
        # 2080th or a twelfth of a salary. Guessing one would quote a number
        # the applicant never agreed to.
        for label in (
            "What is your expected daily rate?",
            "¿Podrías informarnos cuál es tu tarifa diaria?",
            "Quel est votre tarif journalier ?",
        ):
            with self.subTest(label=label):
                self.assertIsNone(self._preset(label))

    def test_the_key_never_disagrees_with_the_figure(self):
        # A "brut annuel" question preset as the annual figure but keyed as
        # salary_monthly would remember a yearly amount as a monthly one.
        expected = {self.monthly: "salary_monthly", self.annual: "salary_annual"}
        for label in (
            "Cual es tu sueldo pretendido para esta posición?",
            "Quelles sont vos prétentions salariales ? (En brut annuel €)",
            "¿Cuáles son tus expectativas salariales brutas al año?",
            "What are your gross annual salary expectations?",
            "What is your current salary?",
        ):
            with self.subTest(label=label):
                figure = self._preset(label)
                self.assertEqual(self.engine._semantic_key(label), expected[figure])

    def test_a_pay_question_is_not_filed_as_a_skill(self):
        # This one was stored under
        # semantic::skill::cuál_es_tu_expectativa_salarial_para_esta_nueva_...
        self.assertEqual(
            self.engine._semantic_key(
                "¿Cuál es tu expectativa salarial para esta nueva oportunidad?"
            ),
            "salary_monthly",
        )

    def test_the_model_is_told_the_country_pay_figures(self):
        import app.easy_ai as easy_ai

        block = easy_ai._facts_block(self.config["profile"], self.MADRID)
        self.assertIn(f"MONTHLY salary: {self.monthly} EUR", block)
        self.assertIn(f"ANNUAL salary: {self.annual} EUR", block)

        prague = easy_ai._facts_block(self.config["profile"], "Prague, Czechia")
        self.assertIn("CZK", prague)


class ExperienceEstimateTests(unittest.TestCase):
    """An unknown number of years is estimated as 2, not 3."""

    def test_the_prompt_asks_for_two(self):
        import app.easy_ai as easy_ai

        prompt = easy_ai._SYSTEM_PROMPT
        self.assertIn("answer 2 - never 3", prompt)
        self.assertNotIn("2 or 3", prompt)


if __name__ == "__main__":
    unittest.main()
