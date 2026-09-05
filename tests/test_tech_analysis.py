"""Advert parsing: aliases, sections, years, locations, classification, miner.

These cover the parts of the skills-gap analysis that silently produce wrong
numbers rather than an error - a prefilter that skips a real match, a section
heading that swallows the requirements after it, a location column that is
really a company name, a job title filed under the wrong discipline.  Pure
logic, no database, no browser:

    .venv\\Scripts\\python.exe -m unittest tests.test_tech_analysis
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import tech_dictionary  # noqa: E402
from app.tech_analysis import (  # noqa: E402
    TECHNOLOGIES,
    AdvertFit,
    Analysis,
    Demand,
    UnknownTerm,
    _compiled,
    category_label,
    find_technologies,
    location_country,
    mine_unknown_terms,
    read_advert,
    seniority,
    split_sections,
    title_family,
    work_mode,
    years_in,
)
from app.tech_dictionary import (  # noqa: E402
    BUILTIN,
    CATEGORY_LABELS,
    suggest_category,
)


def advert(**overrides) -> AdvertFit:
    """An AdvertFit with everything filled in, so tests only state what matters."""
    fields = dict(job_id="1", title="", company="", country="", mode="",
                  family="Other", level="Mid", captured_at="")
    fields.update(overrides)
    return AdvertFit(**fields)


class TestAliases(unittest.TestCase):
    """The literal prefilter must never hide a match the regex would find."""

    CASES = (
        ("checkpoint firewall", "Firewalls"),
        ("Check Point cluster", "Firewalls"),
        ("ISO27001 audit", "ISO 27001"),
        ("iso 27001 certified", "ISO 27001"),
        ("TCP/IP fundamentals", "Routing & Switching"),
        ("node.js services", "JavaScript / TypeScript"),
        ("nodejs services", "JavaScript / TypeScript"),
        ("written in C++", "C / C++"),
        ("a Go microservice", "Go"),
        ("golang experience", "Go"),
        (".NET Core", ".NET / C#"),
        ("helpdesk shifts", "ITSM / ITIL"),
        ("help desk shifts", "ITSM / ITIL"),
        ("Active Directory and GPO", "Active Directory"),
        ("firewalls", "Firewalls"),
        # Added after the miner surfaced them in real adverts.
        ("Bicep templates", "Infrastructure as Code"),
        ("Enterprise Manager Cloud Control (EMCC)", "Oracle"),
        ("Polarion ALM", "MBSE / SysML"),
        ("a managed service provider", "MSP / Managed Services"),
        ("Dockerfiles and compose", "Docker"),
        ("RBAC policies", "IAM / SSO"),
        ("Hadoop and HDFS", "Big Data"),
        ("PowerEdge with iDRAC", "Dell"),
    )

    def test_aliases_match(self):
        for text, expected in self.CASES:
            with self.subTest(text=text):
                self.assertIn(expected, find_technologies(text))

    def test_every_entry_is_prefiltered(self):
        # An entry with no usable literal falls back to running its regex on
        # every line of every advert. That is allowed, but should be noticed.
        without = [name for name, (_, _, anchors) in _compiled().items() if not anchors]
        self.assertEqual(without, [])

    def test_word_boundaries_hold(self):
        self.assertNotIn("Active Directory", find_technologies("we read the address"))
        self.assertNotIn("Java", find_technologies("javascript developer"))
        self.assertNotIn("AWS", find_technologies("he was awstruck"))

    def test_table_is_well_formed(self):
        for name, (category, aliases) in TECHNOLOGIES.items():
            with self.subTest(name=name):
                self.assertTrue(aliases, f"{name} has no aliases")
                self.assertIn(category, CATEGORY_LABELS,
                              f"{name} is in unknown category {category!r}")

    def test_category_labels_are_translated(self):
        self.assertEqual(category_label("Security"), "Security")
        self.assertEqual(category_label("Nonexistent"), "Nonexistent")


class TestSections(unittest.TestCase):
    ADVERT = """About the job
About Us
We are a great company with Kubernetes in our name only.
Requirements
Strong Linux administration
5+ years of experience with:
Ansible
Terraform
Nice to have
Docker knowledge
What we offer
Free Azure certification vouchers
"""

    def test_requirements_outrank_boilerplate(self):
        buckets, _, _ = read_advert(self.ADVERT)
        self.assertEqual(buckets.get("Linux"), "required")
        self.assertEqual(buckets.get("Docker"), "optional")

    def test_benefits_section_is_not_demand(self):
        buckets, _, _ = read_advert(self.ADVERT)
        self.assertNotIn("Azure", buckets)

    def test_company_blurb_is_not_demand(self):
        buckets, _, _ = read_advert(self.ADVERT)
        self.assertNotIn("Kubernetes", buckets)

    def test_years_carry_into_the_list_they_introduce(self):
        _, years, asked = read_advert(self.ADVERT)
        self.assertEqual(years.get("Ansible"), 5.0)
        self.assertEqual(years.get("Terraform"), 5.0)
        self.assertEqual(asked, 5.0)

    def test_unlabelled_text_still_counts(self):
        buckets, _, _ = read_advert("We need someone who knows Proxmox well.")
        self.assertEqual(buckets.get("Proxmox"), "neutral")

    def test_headings_keep_their_own_content(self):
        pairs = split_sections("Requirements\nStrong Python")
        self.assertEqual([bucket for bucket, _ in pairs], ["required", "required"])

    def test_years_in_reads_several_languages(self):
        self.assertEqual(years_in("min. 3 years of experience"), 3.0)
        self.assertEqual(years_in("en az 4 yıl deneyim"), 4.0)
        self.assertEqual(years_in("legalább 2 év tapasztalat"), 2.0)
        self.assertEqual(years_in("almeno 5 anni"), 5.0)
        self.assertIsNone(years_in("a great place to work"))


class TestLocation(unittest.TestCase):
    def test_country_is_the_last_part(self):
        self.assertEqual(location_country("Lisbon, Portugal (Hybrid)"), "Portugal")
        self.assertEqual(location_country("Poland (Remote)"), "Poland")
        self.assertEqual(
            location_country("Madrid, Community of Madrid, Spain (On-site)"), "Spain"
        )

    def test_a_company_in_the_location_column_is_rejected(self):
        self.assertEqual(location_country("SWJ Portugal Engineering Solutions"), "")
        self.assertEqual(location_country("Acme GmbH"), "")

    def test_a_metro_area_is_not_a_country(self):
        self.assertEqual(location_country("Lisbon Metropolitan Area (Hybrid)"), "")

    def test_work_mode(self):
        self.assertEqual(work_mode("Lisbon, Portugal (Hybrid)"), "Hybrid")
        self.assertEqual(work_mode("Poland (Remote)"), "Remote")
        self.assertEqual(work_mode("Rome, Latium, Italy (On-site)"), "On-site")
        self.assertEqual(work_mode("Rome, Latium, Italy"), "")


class TestClassification(unittest.TestCase):
    def test_families(self):
        self.assertEqual(title_family("Senior Network Engineer"), "Network")
        self.assertEqual(title_family("DevOps Engineer"), "Cloud / DevOps")
        self.assertEqual(title_family("IT Support Specialist"), "Support / Helpdesk")
        self.assertEqual(title_family("Data Engineer"), "Data")
        self.assertEqual(title_family("Sistem Uzmanı"), "System / Infrastructure")
        self.assertEqual(title_family("Marketing Lead"), "Other")

    def test_a_specific_marker_beats_the_generic_one(self):
        # "System Engineer" alone is system administration; traction is not.
        self.assertEqual(title_family("System Engineer"), "System / Infrastructure")
        self.assertEqual(title_family("Traction System Engineer"),
                         "Embedded / Industrial")

    def test_the_body_classifies_a_title_that_says_nothing(self):
        # The body only votes through its strongest markers, so it decides the
        # vague titles and leaves a clear one ("Systems Engineer") alone.
        body = "You will own spacecraft avionics and satellite platform design."
        self.assertEqual(title_family("Technical Specialist"), "Other")
        self.assertEqual(title_family("Technical Specialist", body),
                         "Embedded / Industrial")
        self.assertEqual(title_family("Systems Engineer", body), "System / Infrastructure")

    def test_seniority_from_the_title(self):
        self.assertEqual(seniority("Senior Systems Engineer"), "Senior")
        self.assertEqual(seniority("Junior DevOps Engineer"), "Junior")
        self.assertEqual(seniority("Lead Platform Engineer"), "Lead / Principal")
        self.assertEqual(seniority("Head of Infrastructure"), "Manager")

    def test_a_silent_title_is_not_called_mid(self):
        # 91% of the real corpus is "System Engineer" and titles like it, and
        # calling every one of them Mid was a claim none of them made.
        self.assertEqual(seniority("Systems Engineer"), "Unstated")
        self.assertEqual(seniority(""), "Unstated")

    def test_the_years_decide_when_the_title_does_not(self):
        self.assertEqual(seniority("Systems Engineer", 8.0), "Senior")
        self.assertEqual(seniority("Systems Engineer", 5.0), "Mid")
        self.assertEqual(seniority("Systems Engineer", 2.0), "Junior")
        # A stated title still outranks the years the advert happens to name.
        self.assertEqual(seniority("Junior Systems Engineer", 8.0), "Junior")

    def test_a_subdivision_code_resolves_to_its_country(self):
        self.assertEqual(location_country("Toronto, ON (Hybrid)"), "Canada")
        self.assertEqual(location_country("Austin, TX (Remote)"), "United States")
        # An abbreviation nobody taught us is dropped, not invented into a
        # country that then sits in the table beside the real ones.
        self.assertEqual(location_country("Somewhere, ZZ"), "")


class TestMiner(unittest.TestCase):
    def test_finds_an_unknown_tool_beside_a_known_one(self):
        body = "Our stack: Kubernetes, Terraform and Zyzzyvax for the data side."
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        self.assertIn("Zyzzyvax", terms)

    def test_keeps_the_line_it_was_found_on(self):
        body = "Our stack: Kubernetes, Terraform and Zyzzyvax for the data side."
        found = {item.term: item for item in mine_unknown_terms([(body, "", "")])}
        self.assertIn("Kubernetes", found["Zyzzyvax"].context)

    def test_ignores_prose_and_headings(self):
        body = (
            "Key Responsibilities\n"
            "You will have hands-on, day-to-day, cross-functional Linux work.\n"
            "Change Management is part of the role.\n"
        )
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        for noise in ("hands-on", "day-to-day", "Key", "Change", "Management"):
            self.assertNotIn(noise, terms)

    def test_ignores_half_of_a_known_alias(self):
        body = "You will run Active Directory and Windows Server estates daily."
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        for half in ("Active", "Directory", "Windows", "Server"):
            self.assertNotIn(half, terms)

    def test_ignores_a_known_alias_wearing_a_plural(self):
        body = "You will write Dockerfiles for Kubernetes and Terraform stacks."
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        self.assertNotIn("Dockerfiles", terms)

    def test_ignores_the_employers_own_name(self):
        body = "Contoso is hiring. At Contoso we run Linux and Contoso tooling."
        terms = [item.term for item in mine_unknown_terms([(body, "", "Contoso")])]
        self.assertNotIn("Contoso", terms)


class TestDictionaryOverlay(unittest.TestCase):
    """The layer the GUI writes: accepted terms and dismissed ones."""

    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self._saved = tech_dictionary.OVERLAY
        tech_dictionary.OVERLAY = Path(self._dir.name) / "tech_dictionary.json"
        tech_dictionary.reset_cache()

    def tearDown(self):
        tech_dictionary.OVERLAY = self._saved
        tech_dictionary.reset_cache()
        self._dir.cleanup()

    def test_adding_a_term_merges_over_the_builtin_table(self):
        self.assertNotIn("Zyzzyvax", tech_dictionary.technologies())
        self.assertTrue(tech_dictionary.add_term("Zyzzyvax", "Data", ("zyzzyvax",)))
        merged = tech_dictionary.technologies()
        self.assertEqual(merged["Zyzzyvax"], ("Data", ("zyzzyvax",)))
        self.assertEqual(len(merged), len(BUILTIN) + 1)

    def test_a_user_entry_can_correct_a_builtin_one(self):
        name = next(iter(BUILTIN))
        tech_dictionary.add_term(name, "Other", ("something-else",))
        self.assertEqual(tech_dictionary.technologies()[name],
                         ("Other", ("something-else",)))
        self.assertTrue(tech_dictionary.remove_term(name))
        self.assertEqual(tech_dictionary.technologies()[name], BUILTIN[name])

    def test_an_unknown_category_falls_back_rather_than_breaking(self):
        tech_dictionary.add_term("Zyzzyvax", "NoSuchCategory")
        self.assertEqual(tech_dictionary.technologies()["Zyzzyvax"][0], "Other")

    def test_ignoring_a_term_hides_it_from_the_miner(self):
        body = "Our stack: Kubernetes, Terraform and Zyzzyvax for the data side."
        self.assertTrue(tech_dictionary.ignore_term("Zyzzyvax"))
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        self.assertNotIn("Zyzzyvax", terms)
        self.assertTrue(tech_dictionary.unignore_term("Zyzzyvax"))
        terms = [item.term for item in mine_unknown_terms([(body, "", "")])]
        self.assertIn("Zyzzyvax", terms)

    def test_accepting_a_term_clears_it_from_the_dismissed_list(self):
        tech_dictionary.ignore_term("Zyzzyvax")
        tech_dictionary.add_term("Zyzzyvax", "Data")
        self.assertEqual(tech_dictionary.ignored_terms(), set())

    def test_the_file_stays_readable_json(self):
        tech_dictionary.add_term("Zyzzyvax", "Data", ("zyzzyvax",))
        data = json.loads(tech_dictionary.OVERLAY.read_text(encoding="utf-8"))
        self.assertEqual(data["entries"]["Zyzzyvax"]["category"], "Data")

    def test_category_guess_uses_the_surrounding_line(self):
        self.assertEqual(
            suggest_category("Zyzzyvax", "Terraform, Vault and Zyzzyvax for secrets"),
            "Security",
        )
        self.assertEqual(
            suggest_category("Zyzzyvax", "our data warehouse and analytics stack"),
            "Data",
        )


class TestScoring(unittest.TestCase):
    def test_no_shortfall_once_the_asked_years_are_met(self):
        entry = Demand(name="Linux", category="OS", demand=50.0, my_years=6.0)
        entry.years_asked = [3.0, 5.0]
        self.assertEqual(entry.need_years, 4.0)
        self.assertEqual(entry.gap, 0.0)

    def test_missing_entirely_scores_the_full_demand(self):
        entry = Demand(name="Bash", category="Automation", demand=40.0)
        self.assertEqual(entry.gap, 40.0)

    def test_partial_knowledge_scores_less_than_none(self):
        shallow = Demand(name="Azure", category="Cloud", demand=40.0, my_years=2.0)
        none = Demand(name="Azure", category="Cloud", demand=40.0)
        self.assertLess(shallow.gap, none.gap)
        self.assertGreater(shallow.gap, 0)

    def test_must_share(self):
        entry = Demand(name="Git", category="CI/CD", adverts=4, required_in=3)
        self.assertEqual(round(entry.must_share, 2), 0.75)

    def test_a_thin_advert_is_not_scored(self):
        thin = advert(wanted=["Linux"], have=["Linux"])
        self.assertFalse(thin.scored)
        fat = advert(wanted=["Linux", "Git", "Bash", "Azure"], have=["Linux", "Git"])
        self.assertTrue(fat.scored)
        self.assertEqual(fat.fit, 50)

    def test_an_advert_with_nothing_recognised_is_off_target(self):
        self.assertTrue(advert(wanted=[]).off_target)
        self.assertTrue(advert(wanted=["Linux"]).off_target)
        self.assertFalse(advert(wanted=["Linux", "Git"]).off_target)


class TestCategoryRollup(unittest.TestCase):
    def build(self) -> Analysis:
        demand = {
            "Git": Demand(name="Git", category="CI/CD", demand=40.0),
            "Jenkins": Demand(name="Jenkins", category="CI/CD", demand=20.0),
            "Linux": Demand(name="Linux", category="OS", demand=30.0, my_years=5.0),
            "Unused": Demand(name="Unused", category="Data"),
        }
        from collections import Counter

        return Analysis(demand=demand, families=Counter(), adverts=3, questions=0)

    def test_rolls_up_demand_and_coverage_per_area(self):
        rows = {row.key: row for row in self.build().categories()}
        self.assertEqual(rows["CI/CD"].demand, 60.0)
        self.assertEqual((rows["CI/CD"].covered, rows["CI/CD"].total), (0, 2))
        self.assertEqual((rows["OS"].covered, rows["OS"].total), (1, 1))
        self.assertEqual(rows["OS"].coverage, 1.0)

    def test_areas_with_no_demand_are_left_out(self):
        self.assertNotIn("Data", {row.key for row in self.build().categories()})

    def test_strongest_demand_comes_first(self):
        rows = self.build().categories()
        self.assertEqual(rows[0].key, "CI/CD")
        self.assertEqual(rows[0].label, "CI/CD & Release")


class TestLearningPath(unittest.TestCase):
    """What a technology is worth, measured against the adverts themselves."""

    def build(self, my_years: dict[str, float] | None = None) -> Analysis:
        from collections import Counter

        mine = my_years or {}
        names = ("Linux", "Bash", "Git", "Docker")
        demand = {
            name: Demand(name=name, category="OS", demand=50.0,
                         my_years=mine.get(name))
            for name in names
        }
        # Four adverts, each wanting all four technologies, so the arithmetic
        # is checkable by hand: one technology is a quarter of every advert.
        fits = []
        for index in range(4):
            wanted = list(names)
            have = [name for name in wanted if mine.get(name)]
            fits.append(AdvertFit(
                job_id=str(index), title="", company="", country="", mode="",
                family="Other", level="Unstated", captured_at="",
                wanted=wanted, have=have,
                missing=[n for n in wanted if n not in have],
            ))
        return Analysis(demand=demand, families=Counter(), adverts=4,
                        questions=0, fits=fits)

    def test_a_quarter_of_every_advert_is_25_points(self):
        step = self.build().learning_path(limit=1)[0]
        self.assertEqual(step.gain, 25.0)
        self.assertEqual(step.average_fit, 25.0)
        self.assertEqual(step.adverts, 0)  # Demand counts were never populated

    def test_the_path_reaches_a_full_match(self):
        steps = self.build().learning_path()
        self.assertEqual(len(steps), 4)
        self.assertEqual(steps[-1].average_fit, 100.0)
        self.assertEqual(steps[-1].total_unlocked, 4)

    def test_nothing_crosses_the_bar_until_the_shortfall_closes(self):
        # Three of four is 75%, still under the bar, so the first three steps
        # unlock nothing at all and the fourth unlocks every advert at once.
        # This is the half of the measure that is NOT order-independent.
        steps = self.build().learning_path(bar=80)
        self.assertEqual([step.unlocked for step in steps], [0, 0, 0, 4])
        self.assertEqual([step.gain for step in steps], [25.0, 25.0, 25.0, 25.0])

    def test_what_is_already_known_is_not_offered(self):
        steps = self.build({"Linux": 5.0}).learning_path()
        self.assertNotIn("Linux", [step.name for step in steps])
        self.assertEqual(len(steps), 3)

    def test_no_scored_adverts_means_no_path(self):
        from collections import Counter

        empty = Analysis(demand={}, families=Counter(), adverts=0, questions=0)
        self.assertEqual(empty.learning_path(), [])


class TestUnknownTerm(unittest.TestCase):
    def test_shape(self):
        item = UnknownTerm(term="Zyzzyvax", adverts=2, example="Job", context="line")
        self.assertEqual((item.term, item.adverts), ("Zyzzyvax", 2))


if __name__ == "__main__":  # pragma: no cover - manual run
    unittest.main()
