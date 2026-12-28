"""Sections the applicant adds rows to: languages, work history, education.

Split out of the single 13,756-line ``form_engine.py``. The methods are
unchanged; only their address is new.
"""

from __future__ import annotations

from app import applicant

from .... import obs
from ..ai.form_agent_v2 import STRUCTURED_KINDS
from ..ai.form_agent_v2 import classify_intent
from ..ai.form_agent_v2 import language_level_option
from ..ai.form_agent_v2 import level_is_fluent
from ..models import DetectedField
from ..utils import find_option
from ..utils import normalize_text
from dataclasses import replace
import re
from urllib.parse import urlsplit
from .common import (
    _format_history_date_for_field,
    _parse_history_date,
)
from .constants import FormEngineConstants


class RepeatableSectionMixin(FormEngineConstants):
    """Sections the applicant adds rows to: languages, work history, education."""

    def _preferred_language_rows(self) -> list[tuple[str, str, str]]:
        """Return deterministic language rows in the order we want to submit.

        The project profile stores human-friendly levels (Professional,
        Conversational) while many ATSs use LinkedIn-style proficiency labels.
        Keep the source value here and map it against each form's *real* options
        at execution time.
        """
        data = dict(getattr(self, "profile_data", {}) or {})
        prefs = dict(data.get("preferences") or {})
        if not prefs:
            try:
                prefs = dict(getattr(self.answer_engine.profile, "preferences", {}) or {})
            except Exception:
                prefs = {}
        # EVERY LANGUAGE THE RECORD HAS, NOT THE TWO THAT WERE HARD-CODED.
        #
        # This asked for "english_level" and "german_level" by name, so the
        # applicant's NATIVE language -- stored as turkish_level: Native --
        # was never offered to a form at all. Reading the keys means adding a
        # language to the profile is enough; nothing here needs editing.
        #
        # The CEFR key was wrong too: it asked for "<lang>_cefr_level" while
        # the record writes "<lang>_cefr", so the grade came back empty every
        # time and the scale placer never saw the more precise of the two
        # records. Both spellings are accepted now.
        rows: list[tuple[str, str, str]] = []
        empty = {"", "none", "no", "not applicable", "n a", "yok"}
        for key in list(prefs):
            match = re.fullmatch(r"([a-z]+)_level", str(key))
            if match is None:
                continue
            value = str(prefs.get(key) or "").strip()
            if normalize_text(value) in empty:
                continue
            language = match.group(1).replace("_", " ").title()
            cefr = str(
                prefs.get(f"{match.group(1)}_cefr")
                or prefs.get(f"{match.group(1)}_cefr_level")
                or ""
            ).strip()
            rows.append((language, value, cefr))

        # A form that accepts only one or two rows must get the strongest ones.
        # A native language listed last is a native language left out.
        def strength(row: tuple[str, str, str]) -> int:
            level = normalize_text(f"{row[1]} {row[2]}")
            for rank, marker in enumerate((
                "native", "mother tongue", "bilingual", "c2",
                "fluent", "professional", "advanced", "c1",
                "intermediate", "conversational", "b2", "b1",
                "basic", "elementary", "beginner", "a2", "a1",
            )):
                if marker in level:
                    return rank
            return 99

        rows.sort(key=strength)
        return rows

    @staticmethod
    def _is_site_language_menu(field: DetectedField) -> bool:
        """SuccessFactors' header "Language" showing "English US (English US)".

        Counted as the first spoken-language row, it cost Turkish its row and
        English was entered twice (2026-12-26).
        """
        shown = re.sub(r"[\u200e\u200f]", "", str(field.value or "")).strip()
        return not field.required and bool(re.fullmatch(r"(.{3,40}?)\s*\(\1\)", shown))

    @classmethod
    def _is_language_name_field(cls, field: DetectedField) -> bool:
        if field.kind not in STRUCTURED_KINDS or cls._is_site_language_menu(field):
            return False
        label = normalize_text(field.label)
        # A LEVEL LIST LABELLED "LANGUAGE" IS THE LEVEL. CVWarehouse names both
        # boxes of a row "Idioma"; counted as two language boxes, row 2 took
        # record 1 again (Turco twice, English never added).
        options = {normalize_text(option) for option in field.options or []}
        if options and not (options & cls._LANGUAGE_ONLY_NAMES) and not (
            options & {normalize_text(a) for a in cls._language_option_aliases("English")}
        ) and cls._is_language_proficiency_field(field):
            return False
        if label in {
            "language", "languages", "language name", "spoken language",
            "language spoken", "sprache", "taal",
            "sprak", "sprog", "kieli", "jezyk", "idioma", "lingua", "langue", "nyelv", "jazyk",
        }:
            return True
        # A list of majors names languages too ("Arabic", "English"): Roche's
        # Field of Study counted as a language row and German was never added.
        if re.search(r"\b(study|studies|major|degree|discipline|subject|faculty|school|course)\b", label):
            return False
        # THE LIST SAYS WHAT THE CONTROL IS. PeopleForce's row select has no
        # label of its own -- only "-- Select --" -- and borrows whatever text
        # sits nearest; a list of 185 language names cannot be anything else.
        options = {normalize_text(option) for option in field.options or []}
        if "english" in options and bool(options & cls._LANGUAGE_ONLY_NAMES):
            return True
        # Same list in another language: its own word for English among
        # names only a language list carries (sv-SE "Engelska" + "Arabiska").
        english = {normalize_text(a) for a in cls._language_option_aliases("English")}
        others = {"arabiska", "hindi", "mandarin", "arabisch", "arabe", "arabo", "arabski", "arabia"}
        return bool(options & english) and bool(options & (others | cls._LANGUAGE_ONLY_NAMES))

    @classmethod
    def _is_language_proficiency_field(cls, field: DetectedField) -> bool:
        label = normalize_text(field.label)
        if field.kind not in STRUCTURED_KINDS:
            return False
        if any(token in label for token in (
            "proficiency", "language level", "proficiency level", "sprachkenntnis",
            "kenntnisniveau", "taalniveau",
        )):
            return True
        # A bare skill name is only a language column INSIDE a language row.
        # "Overall" and "Reading" are ordinary words; the caller checks that a
        # Language control precedes this one before trusting the match.
        if label in cls._LANGUAGE_SKILL_LABELS:
            return True
        # A CEFR scale is a level column whatever it is labelled -- PeopleForce's
        # borrowed the Resume hint "Allowed formats: .doc, .docx". The caller
        # still demands a Language control before it.
        options = [normalize_text(option) for option in field.options or []]
        rungs = sum(
            1 for option in options
            if re.search(r"\b[abc][12]\b|beginner|elementary|intermediate|advanced|fluent|native|proficient", option)
        )
        if len(options) >= 3 and rungs * 2 >= len(options) and rungs >= 3:
            return True
        # The shared ladder knows the other languages' rung words
        # (Talentsoft sv-SE "Nivå": Flytande / Medel / Nybörjare / Tvåspråkig).
        from ..ai.option_matching import options_form_level_scale
        return len(options) >= 3 and options_form_level_scale(field.options or [])

    @staticmethod
    def _is_language_fluent_flag_field(field: DetectedField) -> bool:
        """Workday's "I am fluent in this language." tick, per language row.

        It names no language and asks no level, so it reached the model as a
        bare yes/no and came back ticked for a language the record grades A1 --
        a fluency claim the applicant never made.
        """
        label = normalize_text(field.label)
        return field.kind in {"checkbox", "checkbox_group", "radio", "select"} and (
            "fluent in this language" in label
            or "i am fluent in this" in label
        )

    @staticmethod
    def _language_option_aliases(language: str) -> tuple[str, ...]:
        if normalize_text(language) == "english":
            return ("English", "Englisch", "Anglais", "Ingles", "Inglés", "Inglese",
                    "Engelska", "Engelsk", "Englanti", "Angielski", "Engels", "Inglês", "Angol", "Anglický")
        if normalize_text(language) == "german":
            return ("German", "Deutsch", "Almanca", "Allemand", "Tedesco", "Alemán",
                    "Tyska", "Tysk", "Saksa", "Niemiecki", "Duits", "Alemão", "Német", "Německý")
        return applicant.language_spellings(language) or (language,)

    def _is_language_list_field(self, field: DetectedField) -> bool:
        """A multi-select whose options are languages ("Languages:", "What
        languages do you speak fluently?"). "Programming languages" offers no
        English row, so it is not one. Greenhouse lists its rows only once
        opened; then the label alone decides."""
        if not getattr(field, "multiple", False) or field.kind not in {"select", "combobox"}:
            return False
        if self._is_language_name_field(field):
            return True
        label = normalize_text(field.label)
        if not re.search(r"\b(languages?|sprachen?|idiomas?|linguas?|langues?|talen|diller)\b", label):
            return False
        options = list(field.options or [])
        if options:
            return any(
                find_option(alias, options, threshold=0.95)
                for alias in self._language_option_aliases("English")
            )
        return not re.search(r"programm|coding|scripting|software|computer|query|markup|framework", label)

    def _language_list_answer(self, field: DetectedField) -> str | None:
        """Every language of the record, one chip each, for a language list.

        The row rule in ``_repeatable_language_answer`` hands a Language control
        ONE language by DOM position -- right for Language + Proficiency rows,
        wrong for a list box: careers-page.com (LUZA) "Languages:" was submitted
        with the single chip "Turkish" while the record holds three. A question
        that asks only fluent (or native) languages takes only those. Only
        languages the list offers are named when the list is known.
        """
        desired = self._preferred_language_rows()
        label = normalize_text(field.label)
        if any(token in label for token in ("native", "mother tongue", "muttersprache", "anadil", "first language")):
            desired = [row for row in desired if "native" in normalize_text(f"{row[1]} {row[2]}")]
        elif any(token in label for token in ("fluent", "fliessend", "fliesend", "fluente", "courant", "vloeiend", "akici")):
            desired = [row for row in desired if level_is_fluent(row[1], row[2])]
        options = list(field.options or [])
        picked: list[str] = []
        for language, _level, _cefr in desired:
            choice = language
            if options:
                choice = next(
                    (hit for alias in self._language_option_aliases(language)
                     if (hit := find_option(alias, options, threshold=0.95))),
                    None,
                )
            if choice and choice not in picked:
                picked.append(choice)
        return "||".join(picked) or None

    @staticmethod
    def _proficiency_option_candidates(language: str, level: str) -> tuple[str, ...]:
        norm = normalize_text(level)
        if any(token in norm for token in ("native", "bilingual", "mother tongue", "c2")):
            return ("Native or bilingual proficiency", "Native", "Bilingual", "C2", level)
        if normalize_text(language) == "english" and any(token in norm for token in ("professional", "advanced", "c1")):
            return (
                "Professional working proficiency", "Full professional proficiency",
                "Professional", "Advanced", "C1", level,
            )
        if "b1" in norm:
            return (
                "B1", "Intermediate", "Conversational",
                "Limited working proficiency", level,
            )
        if "b2" in norm:
            return (
                "B2", "Upper intermediate", "Professional working proficiency",
                "Intermediate", level,
            )
        if any(token in norm for token in ("conversational", "intermediate")):
            return (
                "B1", "Intermediate", "Conversational",
                "Limited working proficiency", level,
            )
        if any(token in norm for token in ("elementary", "basic", "a1", "a2")):
            return ("Elementary proficiency", "Basic", "A2", "A1", level)
        return (level,)

    def _repeatable_language_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Resolve Language + Proficiency rows without AI.

        The row index is derived from DOM order, so this works for both a single
        pre-rendered row and additional rows mounted after a "+" click.
        """
        desired = self._history_records("language")  # less any language the page does not offer
        if not desired:
            return None
        if self._is_language_list_field(field):
            return self._language_list_answer(field)
        native_rx = re.compile(
            r"native language|mother tongue|anyanyelv|muttersprache|moedertaal|lengua materna|"
            r"langue maternelle|lingua madre|l[ií]ngua materna|ana ?dil",
            re.I,
        )
        # THE NATIVE-LANGUAGE BOX OWNS THE MOTHER TONGUE. Randstad (traffit)
        # asks "Native language" and then "Language 1/2/3": the numbered rows
        # are the OTHER languages. Read together, Turkish went into both.
        if native_rx.search(str(field.label or "")):
            native = [row for row in desired if str(row[1] or "").casefold().startswith("native")]
            if native and self._is_language_name_field(field):
                language = native[0][0]
                if field.options:
                    return self._pick_language_option(language, list(field.options)) or next(
                        (find_option(c, field.options) for c in self._language_option_aliases(language)
                         if find_option(c, field.options)), None)
                return language
            return None
        if any(native_rx.search(str(label)) for label in (
            [item.label for item in fields] + list((self._extracted_names() or {}).values())
        )):
            desired = [row for row in desired if not str(row[1] or "").casefold().startswith("native")] or desired
        # SAVED CARDS ARE ROWS ALREADY GIVEN. Oracle's single editor opens
        # beside the saved "Turkish" card; counted from zero, every new row
        # was Turkish again (then "Turkish, Ottoman", since the list drops a
        # chosen language) and CSC's profile collected fourteen rows.
        saved = self._saved_language_cards(field) if self._is_language_name_field(field) else set()
        if saved:
            desired = [
                row for row in desired
                if not any(card == normalize_text(row[0]) or card.startswith(normalize_text(row[0]) + " ")
                           for card in saved)
            ]
            if not desired:
                return None
        # THE ROW SAYS ITS NUMBER. "Nyelvismeret 2" is the second row whatever
        # the pass has already answered; counting only the pending boxes made
        # every row the first one.
        numbered = re.search(r"(?<!\d)([1-9])\s*\*?\s*$", str(field.label or ""))
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0

        # A language LIST is not a row; it must not shift the rows after it.
        language_positions = [
            i for i, item in enumerate(fields)
            if self._is_language_name_field(item) and not self._is_language_list_field(item)
        ]
        if self._is_language_name_field(field):
            try:
                row_index = language_positions.index(field_index)
            except ValueError:
                row_index = sum(1 for pos in language_positions if pos < field_index)
            if numbered:
                row_index = int(numbered.group(1)) - 1
            if row_index >= len(desired):
                return None
            language = desired[row_index][0]
            if not field.options and field.kind == "combobox":
                typed = self._typed_rows(field, language)
                picked = self._pick_language_option(language, typed) if typed else None
                if picked:
                    return picked
            if field.options:
                picked = self._pick_language_option(language, list(field.options))
                if picked:
                    return picked
                for candidate in self._language_option_aliases(language):
                    choice = find_option(candidate, field.options)
                    if choice:
                        return choice
                return None
            return language

        if self._is_language_proficiency_field(field) or self._is_language_fluent_flag_field(field):
            preceding = [pos for pos in language_positions if pos < field_index]
            # A LEVEL THAT NAMES ITS LANGUAGE answers for that language. SIX:
            # "Do you know German? If yes, at which level?" got Turkish's
            # "Native - Proficiency - C2" from the row order (2026-10-16).
            own = normalize_text(str(field.label or ""))
            named = next((row for row in (self._history_records("language") or [])
                          if normalize_text(str(row[0] or ""))
                          and re.search(rf"\b{re.escape(normalize_text(str(row[0])))}\b", own)), None)
            if named is not None:
                preceding, numbered = [], None
            # A LANGUAGE THE QUESTION NAMES AND THE RECORD DOES NOT HOLD IS
            # NONE. Bombardier: "...proficiency in writing and speaking
            # French?" took English's row by order and went out "Advanced";
            # the record says French: None (2026-11-20).
            if named is None:
                asked = re.search(
                    r"\b(english|german|french|spanish|italian|dutch|portuguese|polish|russian|arabic|chinese|mandarin|"
                    r"cantonese|japanese|korean|hindi|swedish|danish|norwegian|finnish|czech|slovak|romanian|hungarian|"
                    r"greek|hebrew|ukrainian|bulgarian|croatian|serbian|turkish|deutsch|francais|espanol)\b", own)
                if asked:
                    if field.options:
                        # "Not applicable (Role applied for is outside of Canada)"
                        # claims a reason; for a Toronto role it was false (TMX).
                        for word in ("none", "no knowledge", "no", "nil", "not applicable", "beginner", "basic",
                                     "elementary", "a1", "limited"):
                            tail = r"\s*$" if word == "not applicable" else r"\b"
                            hit = next((o for o in field.options if re.match(rf"(?i)\s*{re.escape(word)}{tail}", str(o))), None)
                            if hit:
                                return hit
                        return None
                    return "None"
            if named is None and not preceding and not numbered:
                # A bare "Overall" or "Reading" with no Language control above
                # it is not a language column. Do not answer it from the
                # language record just because the word matched.
                return None
            row_index = len(preceding) - 1
            if numbered:
                row_index = int(numbered.group(1)) - 1
            # THE ROW'S LANGUAGE IS THE ONE ITS OWN BOX SHOWS. Talentsoft
            # restored "Engelska" / "Tyska" from a draft; the levels beside
            # them belong to English and German, whatever order the record
            # lists its languages in.
            shown = str(fields[preceding[-1]].value or "").strip() if preceding else ""
            # A NUMBERED LEVEL UNDER A LANGUAGE LIST belongs to that list's
            # N-th chip. Tieto (SmartRecruiters): "Languages" = English||
            # Turkish||German, then "Level for , language entry 1" took the
            # record's first row (Turkish) and English went out "Native"
            # (2026-11-21).
            if not shown and named is None and numbered:
                lists = [i for i, item in enumerate(fields)
                         if i < field_index and self._is_language_list_field(item)]
                if lists:
                    chips = [c.strip() for c in str(fields[lists[-1]].value or "").split("||") if c.strip()]
                    n = int(numbered.group(1)) - 1
                    if 0 <= n < len(chips):
                        shown = chips[n]
            if named is not None:
                language, level, cefr = named
            elif shown:
                owner = next((
                    row for row in desired
                    if self._pick_language_option(row[0], [shown])
                    or any(find_option(alias, [shown]) for alias in self._language_option_aliases(row[0]))
                ), None)
                if owner is None:
                    return None
                language, level, cefr = owner
            elif row_index >= len(desired):
                return None
            else:
                language, level, cefr = desired[row_index]

            if self._is_language_fluent_flag_field(field):
                # Fluency is a claim, so it is made only where the record
                # supports it. English is C1; German is A1 and this stays No.
                fluent = level_is_fluent(level, cefr)
                if field.options:
                    return find_option("Yes" if fluent else "No", field.options)
                return "Yes" if fluent else "No"

            candidates = self._proficiency_option_candidates(language, level)
            if field.options:
                # Place the documented grade on the scale THIS form offers,
                # before the hand-written candidate list. Workday's own scale
                # reads "1 - Beginner / 2 - Classroom Study / 3 - Intermediate
                # / 4 - Advanced / 5 - Fluent": none of those words appear in
                # the candidates below, so every column fell through to the
                # model. The placer never reaches for a rung above the
                # documented one, which is what keeps A1 off "5 - Fluent".
                placed = language_level_option(list(field.options), level, cefr)
                if placed:
                    return placed
                for candidate in candidates:
                    choice = find_option(candidate, field.options)
                    if choice:
                        return choice
                return None
            # Custom comboboxes often expose their options only after click.
            # Seed the selector with the strongest ATS-standard label rather
            # than the profile shorthand (e.g. Professional -> Professional
            # working proficiency).
            return candidates[0] if candidates else level
        return None

    @classmethod
    def _date_section_part(cls, field: DetectedField) -> str:
        """"month" / "year" / "day" for one half of a split date control.

        Workday renders a date as two spinbuttons whose only labels are
        "Month" and "Year" -- there is no "From (MM/YYYY)" box to format. A
        Workday work-history card therefore reached Review with empty dates,
        because nothing mapped either half to the CV row it belongs to.
        """
        probe = normalize_text(
            f"{field.label} {getattr(field, 'dom_id', '')}"
        )
        if not probe:
            return ""
        # The id says it outright ("dateSectionMonth-input"); the label is the
        # bare word.
        for part, words in cls._DATE_SECTION_WORDS.items():
            if f"datesection{part}" in probe.replace(" ", ""):
                return part
        label = normalize_text(field.label)
        for part, words in cls._DATE_SECTION_WORDS.items():
            if label in words:
                return part
        # "Start Date Month" / "End Date Year" (Oracle, ICAO): the part is
        # the label's last word after a date word (2026-11-21: the whole
        # "01/01/2020" was searched in a month list).
        tail = label.split()[-1] if label.split() else ""
        # A label ending in a WHOLE mask ("From Date MMM d, yyyy", UI5) is a
        # whole date, not its year half (Hydro wrote "2023" into it).
        from .common import date_mask
        if date_mask(str(field.label or "").casefold()):
            return ""
        if re.search(r"\b(?:date|from|to|start|end|since|until)\b", label):
            for part, words in cls._DATE_SECTION_WORDS.items():
                if tail in words:
                    return part
        return ""

    @staticmethod
    def _date_section_role(field: DetectedField) -> str:
        """"start" / "end" for a split date, read from the control's id."""
        probe = normalize_text(
            f"{getattr(field, 'dom_id', '')} {field.label}"
        ).replace(" ", "")
        if any(token in probe for token in (
            "startdate", "firstyear", "fromdate", "datefrom", "begin",
        )):
            return "start"
        if any(token in probe for token in (
            "enddate", "lastyear", "todate", "dateto", "graduation", "completion",
        )):
            return "end"
        return ""

    @classmethod
    def _date_section_value(cls, stored: str, field: DetectedField) -> str | None:
        """The month or year of a CV date, for one half of a split control."""
        part = cls._date_section_part(field)
        if not part:
            return None
        parsed = _parse_history_date(stored)
        if not parsed:
            return None
        year, month, day = parsed
        if part == "year":
            return f"{year:04d}"
        if part == "month" and month:
            # A list of month NAMES takes the name (Oracle: January...).
            import calendar
            name = calendar.month_name[month]
            if any(normalize_text(str(o)) == normalize_text(name) for o in (field.options or [])):
                return name
            short = calendar.month_abbr[month]
            if any(normalize_text(str(o)) == normalize_text(short) for o in (field.options or [])):
                return short
            return f"{month:02d}"
        if part == "day" and day:
            return f"{day:02d}"
        return None

    def _date_in_education_card(self, fields: list[DetectedField], field: DetectedField) -> bool:
        """Do these dates stand in a school's card? Oracle's "Degree, Major, Start
        Date" editor got the first job's dates (BNY, 2026-12-26)."""
        try:
            index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            return False
        for item in [*reversed(fields[:index]), *fields[index + 1:]]:
            found = classify_intent(item.label, item.context_text, kind=item.kind, options=list(item.options or []))
            if found in {"EDUCATION_HISTORY_SCHOOL", "EDUCATION_HISTORY_DEGREE", "EDUCATION_HISTORY_MAJOR", "HIGHEST_EDUCATION"} \
                    or normalize_text(item.label).strip(" *") in {"degree", "major", "field of study", "school", "educator", "discipline"}:
                return True
            if found in {"WORK_HISTORY_EMPLOYER", "WORK_HISTORY_JOB_TITLE", "WORK_HISTORY_DESCRIPTION"}:
                return False
        return False

    def _repeatable_work_history_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Map repeatable employment rows to canonical CV records by DOM order.

        Only facts actually present in ``work_experience`` are eligible.  There
        is deliberately no fallback for supervisor phone, previous salary,
        employment type or leaving reason.
        """
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        key_by_intent = {
            "WORK_HISTORY_EMPLOYER": "company",
            "WORK_HISTORY_JOB_TITLE": "job_title",
            "WORK_HISTORY_DESCRIPTION": "description",
            "WORK_HISTORY_LOCATION": "location",
            "WORK_HISTORY_START_DATE": "start_date",
            "WORK_HISTORY_END_DATE": "end_date",
            "WORK_HISTORY_CURRENT": "is_current",
        }
        source_key = key_by_intent.get(intent)
        # A TEXT BOX TAKES A TITLE, NOT A FLAG. Slalom's "Current Position"
        # free-text box was read as "is this your current position?" and got
        # a bare "No". It names the current job's title, or nothing.
        if source_key == "is_current" and field.kind in {"text", "textarea"} and not field.options:
            current = next(
                (row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("work_experience") or [])
                 if isinstance(row, dict) and row.get("is_current")),
                None,
            )
            if current is None:
                return "Not currently employed"
            return str(current.get("job_title") or "").strip() or None
        if not source_key:
            # A split date has no intent of its own: its label is the bare word
            # "Month" or "Year". The control's id says which date it belongs to.
            role = self._date_section_role(field)
            if role and self._date_section_part(field):
                source_key = "start_date" if role == "start" else "end_date"
            else:
                return None
        if source_key in {"start_date", "end_date"} and self._date_in_education_card(fields, field):
            return None

        rows = list((dict(getattr(self, "profile_data", {}) or {})).get("work_experience") or [])
        if not rows:
            return None
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0
        same_positions = [
            i for i, item in enumerate(fields)
            if classify_intent(
                item.label, item.context_text,
                kind=item.kind, options=list(item.options or []),
            ) == intent
        ]
        try:
            row_index = same_positions.index(field_index)
        except ValueError:
            row_index = sum(1 for pos in same_positions if pos < field_index)
        # Some ATSs collapse a saved employment card and mount only the next
        # editor. In that DOM there is always one visible Employer/Title field,
        # so pure occurrence order would keep replaying profile row 0. The local
        # Add ledger provides the missing collection index without persisting a
        # site-specific selector.
        if len(same_positions) == 1:
            expansion = int(self._repeatable_expand_attempts.get("work_history", 0) or 0)
            if expansion > 0:
                row_index = expansion - 1
        if row_index >= len(rows) or not isinstance(rows[row_index], dict):
            return None
        raw_value = rows[row_index].get(source_key)
        if source_key == "is_current" and raw_value is not None:
            return "Yes" if bool(raw_value) else "No"
        value = str(raw_value or "").strip()
        if value and source_key in {"start_date", "end_date"}:
            part = self._date_section_value(value, field)
            value = part if part is not None else _format_history_date_for_field(value, field)
        return value or None

    def _repeatable_education_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Map one repeatable education control to its canonical profile row."""
        intent = classify_intent(
            field.label, field.context_text,
            kind=field.kind, options=list(field.options or []),
        )
        key_by_intent = {
            "EDUCATION_HISTORY_SCHOOL": "school",
            "EDUCATION_HISTORY_DEGREE": "degree",
            "EDUCATION_HISTORY_MAJOR": "major",
            "EDUCATION_HISTORY_DESCRIPTION": "description",
            "EDUCATION_HISTORY_LOCATION": "location",
            "EDUCATION_HISTORY_START_DATE": "start_date",
            "EDUCATION_HISTORY_END_DATE": "end_date",
            "EDUCATION_HISTORY_CURRENT": "is_current",
        }
        source_key = key_by_intent.get(intent)
        if not source_key:
            role = self._date_section_role(field)
            if role and self._date_section_part(field):
                source_key = "start_date" if role == "start" else "end_date"
            elif intent in {"WORK_HISTORY_START_DATE", "WORK_HISTORY_END_DATE"} and self._date_in_education_card(fields, field):
                source_key = "start_date" if intent == "WORK_HISTORY_START_DATE" else "end_date"
            else:
                return None
        rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("education") or [])
            if isinstance(row, dict)
        ]
        if not rows:
            return None
        try:
            field_index = next(i for i, item in enumerate(fields) if item.fingerprint == field.fingerprint)
        except StopIteration:
            field_index = 0
        same_positions = [
            i for i, item in enumerate(fields)
            if classify_intent(
                item.label, item.context_text,
                kind=item.kind, options=list(item.options or []),
            ) == intent
        ]
        try:
            row_index = same_positions.index(field_index)
        except ValueError:
            row_index = sum(1 for pos in same_positions if pos < field_index)
        if len(same_positions) == 1:
            expansion = int(self._repeatable_expand_attempts.get("education", 0) or 0)
            if expansion > 0:
                row_index = expansion - 1
        if row_index >= len(rows):
            return None
        raw_value = rows[row_index].get(source_key)
        if source_key == "is_current" and raw_value is not None:
            return "Yes" if bool(raw_value) else "No"
        value = str(raw_value or "").strip()
        if value and source_key in {"start_date", "end_date"}:
            part = self._date_section_value(value, field)
            value = part if part is not None else _format_history_date_for_field(value, field)
        if value and source_key == "degree" and field.options and field.kind in {"select", "combobox", "radio"}:
            # A degree LIST names levels ("1st level degree (e.g. Bachelor)");
            # the record's "B.Sc." is placed on it, never above it.
            from ..ai.option_matching import degree_option

            placed = degree_option(list(field.options), {"education": [rows[row_index]]}, {})
            if placed:
                return placed
        return value or None

    def _dependent_source_detail_answer(
        self,
        fields: list[DetectedField],
        field: DetectedField,
    ) -> str | None:
        """Resolve generic ``Please Specify`` children from their live parent.

        Dependency semantics belong to the ordered form, not a site adapter.
        After a referral-source parent is answered, many ATSs enable a second
        control whose own label contains no domain information.  Bind only to
        the nearest preceding structured parent and only when that parent is a
        referral-source question; unrelated ``Please Specify`` fields remain
        unknown and fail closed.
        """
        own = normalize_text(field.label)
        if own not in {
            "please specify", "please specify source", "specify source",
            "please specify where", "source detail", "source details",
        } and not re.fullmatch(  # 'If "Other", please specify.' took "Turkey" (KnowBe4, 2026-12-28)
                r"if (?:you )?(?:selected |chose |answered )?others?,? (?:please )?(?:specify|explain|describe)", own):
            return None
        try:
            index = next(
                i for i, item in enumerate(fields)
                if item.fingerprint == field.fingerprint
            )
        except StopIteration:
            return None
        parent = next((
            item for item in reversed(fields[:index])
            if item.kind in {"select", "combobox", "radio", "checkbox_group"}
        ), None)
        if parent is None:
            return None
        parent_intent = classify_intent(
            parent.label, parent.context_text,
            kind=parent.kind, options=list(parent.options or []),
        )
        parent_value = str(parent.value or "").strip()
        if (
            parent_intent != "REFERRAL_SOURCE"
            or not parent_value
            or self._looks_like_placeholder(parent_value)
        ):
            return None
        candidates = (
            "LinkedIn", "Linkedin", "LinkedIn Job Board",
            "Job board - LinkedIn", "Social media - LinkedIn",
        )
        if field.options:
            for candidate in candidates:
                choice = find_option(candidate, field.options)
                if choice:
                    return choice
            return None
        return "LinkedIn"

    def _mark_section_add_button(self, section: str) -> bool:
        """Tag the Add button that belongs to one repeatable section."""
        words = self._REPEATABLE_SECTION_WORDS.get(section)
        if not words:
            return False
        wanted, forbidden = words
        try:
            return bool(self._scope.evaluate(
                self._SECTION_ADD_JS,
                {"section": section, "wanted": wanted, "forbidden": forbidden},
            ))
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_mark_section_add_button")
            return False

    def _click_section_add_button(self, section: str) -> bool:
        """Press the tagged Add button and let the caller re-observe."""
        try:
            button = self._scope.locator(f'[data-eaa-repeat-add="{section}"]').first
            if not button.count():
                return False
            if not button.is_visible(timeout=300) or not button.is_enabled(timeout=300):
                return False
            # A real click first: SuccessFactors' div[role=button] Add ignores
            # a forced click (no row appeared, the languages stayed empty).
            try:
                button.click(timeout=1500)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_click_section_add_button.normal")
                button.click(force=True, timeout=1200)
            self.page.wait_for_timeout(450)
            self._agent_live_option_cache.clear()
            return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_click_section_add_button")
            return False

    def _row_buttons(self, name: re.Pattern[str]):
        """Buttons with this name, the ones drawn as a target-less link included.

        Taleo's career section draws "Add Work History" and "Save" as
        <a class="btn" href="">: neither was found and the City of Richmond's
        history step was never filled (2026-12-20, 2026-12-22).
        """
        drawn = self.page.locator('a[class*="btn" i]:is([href=""],[href="#"],:not([href]))').filter(has_text=name)
        return self.page.get_by_role("button", name=name).or_(drawn)

    #: Saved cards beside a single-row editor: each holds an Edit/Delete of
    #: its own and no control. The nearest ancestor that has such cards is the
    #: editor's own section (a heading level stops the climb).
    _SAVED_CARDS_JS = r"""
    (el) => {
      const actRx = /^(edit|delete|remove|bearbeiten|l[oö]schen|entfernen|modifier|supprimer|editar|eliminar|bewerken|verwijderen|×|x|menu|more|more options|options|actions|⋮|…|(?:delete|remove|edit)\s+(?:language|row|entry|item))$/i;  // HiBob: a card's only control is aria-label "Menu" (2026-12-21: Turkish x3, English x3)
      const said = b => String(b.getAttribute('aria-label') || b.innerText || '').trim();
      let node = el.parentElement;
      for (let d = 0; node && d < 14 && node !== document.body; d++, node = node.parentElement) {
        const cards = [];
        // Elevato (Seaonics) draws the row's own control as a bare link,
        // <a>Delete language</a>; unread, English was added twice (2026-12-20).
        for (const btn of node.querySelectorAll('button,[role="button"],a')) {
          if (!actRx.test(said(btn))) continue;
          let card = btn.parentElement;
          // HiBob nests its kebab five wrappers below the card text: climb
          // further, but never past a box holding another card's control.
          for (let k = 0; card && k < 8; k++, card = card.parentElement) {
            if (card.contains(el) || card.querySelector('input,select,textarea')) { card = null; break; }
            if ([...card.querySelectorAll('button,[role="button"],a')].filter(b => actRx.test(said(b))).length > 2) { card = null; break; }
            const text = String(card.innerText || '').replace(/\b(edit|delete|remove)\b/gi, '').trim();
            if (text.length > 1) { cards.push(text); break; }
          }
        }
        if (cards.length) return [...new Set(cards)];
        if (node.querySelector(':scope > h1,:scope > h2,:scope > h3,:scope > h4,:scope > legend')) return [];
      }
      return [];
    }
    """

    def _saved_card_texts(self, field: DetectedField) -> list[str]:
        """Texts of the saved cards in this control's own section."""
        if not field.key:
            return []
        try:
            target = self._scope.locator(f'[data-eaa-field="{field.key}"]').first
            if not target.count():
                return []
            return [str(t) for t in (target.evaluate(self._SAVED_CARDS_JS) or []) if str(t).strip()]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_saved_card_texts")
            return []

    def _saved_language_cards(self, field: DetectedField) -> set[str]:
        """Languages already saved as cards in this field's own section."""
        return {
            normalize_text(text.splitlines()[0]) for text in self._saved_card_texts(field)
            if "unnamed" not in text.casefold()
        }

    def _languages_saved_in_section(self, desired: list) -> bool:
        """Does the marked Add button's own section already name every language?"""
        try:
            text = str(self._scope.locator('[data-eaa-repeat-add="languages"]').first.evaluate(
                r"""btn => {
                  let node = btn.parentElement;
                  for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {
                    if (node.querySelector('h1,h2,h3,h4,h5,h6,legend,[class*="title" i],[class*="heading" i]')) {
                      return node.innerText || '';
                    }
                  }
                  return '';
                }"""
            ) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_languages_saved_in_section")
            return False
        shown = f" {normalize_text(text)} "
        names = [normalize_text(str(row[0] if row else "")) for row in desired]
        return bool(names) and all(name and f" {name} " in shown for name in names)

    def _expand_repeatable_language_row(self, fields: list[DetectedField]) -> bool:
        """Click the local Add/+ control when another configured language remains.

        This is intentionally scoped to the nearest Language/Proficiency section;
        a page-wide "+" is never clicked.  It also verifies that a new logical
        Language control appeared before reporting progress.
        """
        desired = self._history_records("language")  # less any language the page does not offer
        if not desired:
            return False
        current = [field for field in fields if self._is_language_name_field(field)]
        if len(current) >= len(desired):
            self._repeatable_completed.add("languages")
            return False
        if self._repeatable_expand_attempts.get("languages", 0) >= len(desired) + 1:
            return False
        # An EMPTY Languages section has no control to anchor on -- Workday
        # renders the heading and a bare "Add", nothing else -- so the
        # anchor-based pass below returns nothing and the applicant's
        # languages are never entered. Open the first row by its heading.
        if not current:
            # A FORM THAT ASKS ITS OWN LANGUAGE QUESTION HAS NO EMPTY SECTION.
            # Rippling: "Which language(s) do you speak?" (one pick list) plus
            # per-language level boxes. Taken for an empty Languages section,
            # the "Add" search clicked the pick list itself, again and again,
            # and left "Czech" chosen over the answered "English".
            if any(
                re.search(r"\b(languages?|sprachen?|idiomas?|langues?|lingue|talen|diller?)\b",
                          normalize_text(str(f.label or "")))
                for f in fields if not self._is_site_language_menu(f)
            ):
                self._repeatable_completed.add("languages")
                return False
            self._scope = self._select_scope()
            if not self._mark_section_add_button("languages"):
                return False
            # SAVED CARDS ARE ROWS TOO. Oracle shows each saved language as a
            # card and no control; read as "no row yet", every pass pressed
            # Add Language again and CSC's profile collected a dozen
            # "Turkish" and "Unnamed Language" rows. The section already
            # naming every profile language is done.
            if self._languages_saved_in_section(desired):
                self._repeatable_completed.add("languages")
                return False
            if self._click_section_add_button("languages"):
                self._repeatable_expand_attempts["languages"] = (
                    self._repeatable_expand_attempts.get("languages", 0) + 1
                )
                self._invalidate_dom_generation("language section opened")
                print("      [COLLECTION] language section opened")
                return True
            return False

        # Do not add the next row while the current one is still incomplete.
        profs = [field for field in fields if self._is_language_proficiency_field(field)]
        if current and any(not self._field_effectively_answered(field) for field in current):
            return False
        if profs and any(field.required and not self._field_effectively_answered(field) for field in profs):
            return False

        self._scope = self._select_scope()
        before = len(current)
        try:
            marked = bool(self._scope.evaluate(
                r"""
                () => {
                  const clean=v=>String(v||'').replace(/\s+/g,' ').trim();
                  const norm=v=>clean(v).normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
                  const visible=el=>{if(!el)return false;const r=el.getBoundingClientRect(),s=getComputedStyle(el);return r.width>2&&r.height>2&&s.display!=='none'&&s.visibility!=='hidden';};
                  document.querySelectorAll('[data-eaa-repeat-add="language"]').forEach(el=>el.removeAttribute('data-eaa-repeat-add'));
                  const controls=[...document.querySelectorAll('select,[role="combobox"],[aria-haspopup="listbox"]')].filter(visible);
                  const anchors=controls.filter(el=>{
                    const id=el.id||'';
                    const lab=id?document.querySelector(`label[for="${(window.__eaaEsc||CSS.escape)(id)}"]`):null;
                    const wrap=el.closest('fieldset,[role="group"],[class*="field" i],[class*="form" i],div');
                    const t=norm([lab?.innerText,el.getAttribute('aria-label'),wrap?.querySelector('label')?.innerText].filter(Boolean).join(' '));
                    return /(?:language|idioma|lingua|linguistic|langue|sprache|sprachkenntnis|taal|jezyk|nyelv|limba|jazyk|kieli|sprog|sprak|yabanci dil)|(?:proficiency|nivel|niveau|livello|poziom|szint|uroven|seviye|fluen)/.test(t);
                  });
                  if(!anchors.length) return false;
                  let roots=[];
                  for(const anchor of anchors.slice(0,8)){
                    let node=anchor.parentElement;
                    for(let depth=0;node&&depth<7;depth++,node=node.parentElement){
                      const t=norm((node.innerText||'').slice(0,2200));
                      // "Aptidões Linguísticas" (CVWarehouse): two "Idioma" selects and no level word.
                      if(/(?:language|idioma|lingua|linguistic|langue|sprache|taal|jezyk|nyelv|limba|jazyk|kieli|sprog|sprak|yabanci dil)/.test(t)
                         &&(/(?:proficiency|level|nivel|niveau|livello|poziom|szint|uroven|seviye|fluen)/.test(t)
                            ||node.querySelectorAll('select,[role="combobox"]').length>=2)) roots.push(node);
                    }
                  }
                  roots=[...new Set(roots)].sort((a,b)=>a.querySelectorAll('*').length-b.querySelectorAll('*').length);
                  for(const root of roots.slice(0,10)){
                    const buttons=[...root.querySelectorAll('button,[role="button"]')].filter(visible);
                    let best=null,bestScore=-1;
                    for(const btn of buttons){
                      const text=norm([btn.innerText,btn.getAttribute('aria-label'),btn.getAttribute('title'),btn.getAttribute('data-testid'),btn.getAttribute('data-button')].filter(Boolean).join(' '));
                      if(/remove|delete|minus|trash|close|clear/.test(text)) continue;
                      let score=0;
                      if(/add.{0,18}language|language.{0,18}add|add-language|add new item|adicionar|anadir|agregar|hinzufugen|ajouter|aggiungi|toevoegen|dodaj|hozzaad|ekle/.test(text)) score+=30;
                      if(text==='+'||/\badd\b/.test(text)) score+=18;
                      const raw=clean(btn.innerText||btn.getAttribute('aria-label')||btn.getAttribute('title')||'');
                      if(raw==='+'||raw==='＋') score+=25;
                      const r=btn.getBoundingClientRect();
                      if(r.width<=70&&r.height<=70&&btn.querySelector('svg')) score+=7;
                      if(score>bestScore){best=btn;bestScore=score;}
                    }
                    if(best&&bestScore>=7){best.setAttribute('data-eaa-repeat-add','language');return true;}
                  }
                  return false;
                }
                """
            ))
        except Exception:
            marked = False
        selector = '[data-eaa-repeat-add="language"]'
        # A row built from a readonly Alpine select (PeopleForce) has no
        # select/combobox node for the anchor pass to stand on; the section's
        # own heading still owns its Add.
        if not marked and self._mark_section_add_button("languages"):
            marked = True
            selector = '[data-eaa-repeat-add="languages"]'
        if not marked:
            return False
        self._repeatable_expand_attempts["languages"] = self._repeatable_expand_attempts.get("languages", 0) + 1
        try:
            button = self._scope.locator(selector).first
            if not button.count() or not button.is_visible() or not button.is_enabled():
                return False
            button.click(force=True, timeout=1200)
            self.page.wait_for_timeout(140)
            refreshed = self.extract_fields()
            after = len([item for item in refreshed if self._is_language_name_field(item)])
            if after > before:
                print(f"      [COLLECTION] language row added: {before} -> {after}")
                # The row map is cached by DOM signature; a cloned row can
                # leave it unchanged, and every new row read as row 1 (Turco
                # three times on CVWarehouse).
                self._repeat_row_cache = None
                self._last_dom_signature = None
                self._agent_live_option_cache.clear()
                return True
        except Exception:
            return False
        return False

    _DUP_TILE_JS = r"""
    () => {
      const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      for (const old of document.querySelectorAll('[data-eaa-dup-tile]')) old.removeAttribute('data-eaa-dup-tile');
      // Oracle draws its history as tiles whose Edit/Remove appear on hover.
      const tiles = [...document.querySelectorAll('[data-profile-item-tile]')].filter(vis);
      const seen = new Set();
      for (const tile of tiles) {
        const text = (tile.innerText || '').replace(/\s+/g, ' ').trim();
        if (!text || text.length > 400) continue;
        // ...or a nameless card the site itself flags: Citco's leftover
        // "Unnamed License / Fields to fix: 1" was opened and "fixed" with a
        // made-up value on every pass until the job looped (2026-12-21).
        const empty = /\b(unnamed|untitled)\b/i.test(text)
          && /no date provided|fields? to fix|champs? à corriger|zu korrigieren/i.test(text);
        const key = text.toLowerCase();
        if (empty || seen.has(key)) {
          tile.setAttribute('data-eaa-dup-tile', '1');
          return text.slice(0, 120);
        }
        seen.add(key);
      }
      return '';
    }
    """

    def _delete_duplicate_or_empty_tile(self) -> bool:
        counter = self.__dict__.setdefault("_dup_tile_deletes", [0])
        if counter[0] >= 6:
            return False
        try:
            text = str(self.page.evaluate(self._DUP_TILE_JS) or "")
            if not text:
                return False
            counter[0] += 1
            tile = self.page.locator('[data-eaa-dup-tile="1"]').first
            tile.scroll_into_view_if_needed(timeout=2000)
            tile.hover(timeout=2000)
            self.page.wait_for_timeout(300)
            remove = tile.locator('button[class*="delete" i], button[aria-label="Remove" i], button[title="Remove" i], button[aria-label*="delete" i], button[title*="delete" i]').first
            remove.click(timeout=2000)
            self.page.wait_for_timeout(700)
            confirm = self.page.locator('[role="dialog"]:visible, [role="alertdialog"]:visible').get_by_role("button", name=re.compile(r"^\s*(?:yes|delete|remove|ok|confirm|evet|sil)\s*$", re.I))
            if confirm.count() and confirm.first.is_visible():
                confirm.first.click(timeout=2000)
                self.page.wait_for_timeout(700)
            print(f"      [HISTORY-TILE] kopya/boş kart silindi: {text[:90]}")
            obs.event("history.duplicate_tile_deleted", tile=text[:160])
            self.__dict__.pop("_repeat_row_cache", None)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_delete_duplicate_or_empty_tile")
            return False

    def _open_invalid_history_tile(self) -> bool:
        attempts = self.__dict__.setdefault("_invalid_tile_attempts", {})
        try:
            # Oracle's timeline paints a card's Edit only under the mouse; the
            # three refused cards showed no button and Submit was pressed
            # again (KIK, 2026-12-25).
            refused = self.page.locator('[data-profile-item-tile][data-profile-item-invalid="true"]:visible')
            for position in range(min(refused.count(), 12)):
                tile = refused.nth(position)
                if tile.locator('button:visible').count():
                    break
                said = normalize_text(re.sub(r"\s+", " ", tile.inner_text(timeout=1500) or "").strip()[:160])
                if attempts.get(said, 0) >= 2:
                    continue
                tile.scroll_into_view_if_needed(timeout=2000)
                tile.hover(timeout=2000)
                self.page.wait_for_timeout(350)
                if tile.locator('button:visible').count():
                    break
            tiles = self.page.evaluate(
                r"""
                () => {
                  const vis = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
                  const out = [];
                  // A mark from the last look stays on its card: the repaired
                  // first card kept "0", the next one got "0" too, and the
                  // first was opened again (UTenn, KIK, 2026-12-25).
                  for (const a of ['data-eaa-invalid-tile-edit', 'data-eaa-foreign-tile-delete'])
                    for (const old of document.querySelectorAll(`[${a}]`)) old.removeAttribute(a);
                  const marked = [...document.querySelectorAll('[class*="invalid" i],[aria-invalid="true"]')]
                    .filter(el => !el.matches('input,select,textarea,[role="combobox"]') && vis(el));
                  for (const tile of marked) {
                    if (tile.querySelector('input,select,textarea')) continue;
                    const edit = [...tile.querySelectorAll('button,[role="button"]')].find(b => vis(b)
                      && /edit|modify|pencil|duzenle|düzenle|bearbeiten|modifier|editar/i.test(
                        [b.className, b.getAttribute('aria-label'), b.getAttribute('title'), b.innerText].join(' '))
                      && !/delete|remove|sil|löschen|supprimer|eliminar/i.test(
                        [b.className, b.getAttribute('aria-label'), b.getAttribute('title')].join(' ')));
                    if (!edit) continue;
                    const text = (tile.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 160);
                    edit.setAttribute('data-eaa-invalid-tile-edit', String(out.length));
                    out.push(text);
                  }
                  return out;
                }
                """
            ) or []
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "_open_invalid_history_tile")
            return False
        # A CARD THAT NAMES A SCHOOL HE NEVER ATTENDED IS NOT HIS RECORD.
        # Akamai (Oracle): the resume import left "Computer Science, Czech
        # Technical University" with its Degree locked; "fixing" it looped
        # thirteen times. It is deleted; their own row is added from the profile.
        schools = [normalize_text(str(row.get("school") or "")) for row in
                   list((dict(getattr(self, "profile_data", {}) or {})).get("education") or [])
                   if isinstance(row, dict) and str(row.get("school") or "").strip()]
        # A COPY OF A CARD AND AN EMPTY CARD ARE NOT HIS RECORD EITHER. Vertiv
        # (Oracle) held "System & Network Assistant Specialist / NORTHWIND" three
        # times and an "Unnamed Major / From No date provided" education card
        # left by earlier attempts; the empty one blocked SUBMIT (2026-11-20).
        if self._delete_duplicate_or_empty_tile():
            return True
        for index, text in enumerate(tiles):
            said = normalize_text(str(text))
            named = re.search(r"\b(?:university|universit[aäeé]t?|college|institute|school|universidad|universita|üniversite|universite)\b", said)
            if schools and named and not any(s and (s in said or said in s) for s in schools):
                try:
                    deleted = bool(self.page.evaluate(
                        r"""(i) => {
                          const edit = document.querySelector(`[data-eaa-invalid-tile-edit="${i}"]`);
                          for (let n = edit.parentElement, d = 0; n && d < 6; n = n.parentElement, d++) {
                            const del = [...n.querySelectorAll('button,[role="button"]')].find(b =>
                              /delete|remove|sil|löschen|supprimer|eliminar/i.test([b.className, b.getAttribute('aria-label'), b.getAttribute('title'), b.innerText].join(' ')));
                            if (del) { del.setAttribute('data-eaa-foreign-tile-delete', '1'); return true; }
                          }
                          return false;
                        }""", index))
                    if deleted:
                        self.page.locator('[data-eaa-foreign-tile-delete="1"]').first.click(timeout=2000)
                        self.page.wait_for_timeout(700)
                        confirm = self.page.locator('[role="dialog"]:visible, [role="alertdialog"]:visible').get_by_role("button", name=re.compile(r"^\s*(?:yes|delete|remove|ok|confirm|evet|sil)\s*$", re.I))
                        if confirm.count() and confirm.first.is_visible():
                            confirm.first.click(timeout=2000)
                            self.page.wait_for_timeout(700)
                        print(f"      [HISTORY-TILE] kayıtta olmayan okul kartı silindi: {str(text)[:90]}")
                        obs.event("history.foreign_tile_deleted", tile=str(text)[:160])
                        self.__dict__.pop("_repeat_row_cache", None)
                        return True
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "_open_invalid_history_tile.delete")
        for index, text in enumerate(tiles):
            key = normalize_text(str(text))
            if attempts.get(key, 0) >= 2:
                continue
            attempts[key] = attempts.get(key, 0) + 1
            try:
                self.page.locator(f'[data-eaa-invalid-tile-edit="{index}"]').first.click(timeout=2000)
                self.page.wait_for_timeout(900)
            except Exception as _obs_exc:
                obs.swallowed(_obs_exc, "_open_invalid_history_tile")
                continue
            print(f"      [HISTORY-TILE] site eksik diyor, kart açıldı: {str(text)[:90]}")
            obs.event("history.invalid_tile_opened", tile=str(text)[:160])
            # The next card asks the same labels: without this its required
            # "Responsibilities" counted as answered (UTenn, 2026-12-25).
            self._invalidate_dom_generation("history row opened")
            return True
        return False

    #: Tag the commit button of an open, filled single-row editor: a visible
    #: button beside a "Cancel" in the same small box, labelled save/add/
    #: update/done, in a box with at least two filled controls.
    _EDITOR_COMMIT_JS = r"""
    () => {
      for (const old of document.querySelectorAll('[data-eaa-editor-commit]')) old.removeAttribute('data-eaa-editor-commit');
      const said = b => String(b.innerText || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
      const shown = b => { const r = b.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
      const commitRx = /^(save|add(?: \w+){0,2}|update|done|speichern|hinzuf\w*|ajouter|enregistrer|guardar|a(?:ñ|n)adir|opslaan|toevoegen)$/i;
      for (const cancel of document.querySelectorAll('button,[role="button"]')) {
        if (!/^(cancel|abbrechen|annuler|cancelar|annuleren)$/i.test(said(cancel)) || !shown(cancel)) continue;
        let box = cancel.parentElement;
        for (let d = 0; box && d < 3; d++, box = box.parentElement) {
          // The PAGE's Cancel is not an editor's. UltiPro ends its whole
          // profile form in "Save and continue | Cancel"; climbing from that
          // Cancel found the section "Add" buttons, and each "commit" opened
          // a new blank row (Germain: an empty Education row, a junk skill).
          if ([...box.querySelectorAll('button,[role="button"],input[type="submit"]')]
              .some(b => b !== cancel && shown(b)
                && /^(save\s*(?:and|&)\s*(?:continue|next)|continue|next|submit|apply|send|review)\b/i.test(said(b) || b.value || ''))) break;
          const commit = [...box.querySelectorAll('button,[role="button"]')]
            .find(b => b !== cancel && shown(b) && commitRx.test(said(b))
              // An icon that only says "Add ..." to a screen reader opens a
              // NEW row (UltiPro's Work Experience "+"): pressed as the
              // commit, it opened 13 blank editors over 11 steps (Germain).
              && !(/^add\b/i.test(said(b)) && !String(b.innerText || '').trim()));
          if (!commit) continue;
          let editor = box;
          for (let k = 0; editor && k < 6; k++, editor = editor.parentElement) {
            const filled = [...editor.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]),textarea')]
              .filter(i => String(i.value || '').trim()).length;
            if (filled >= 2) { commit.setAttribute('data-eaa-editor-commit', '1'); return true; }
          }
          break;
        }
      }
      return false;
    }
    """

    _HUB_SECTION_JS = r"""
    (done) => {
      const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
      document.querySelectorAll('[data-eaa-hub-section]').forEach(e => e.removeAttribute('data-eaa-hub-section'));
      const rx = /^(view\s*\/\s*change|change|edit|update|complete)(\s+details)?\s+(for|of)\b/i;
      for (const a of document.querySelectorAll('a')) {
        const name = clean(a.innerText);
        if (!name || done.includes(name)) continue;
        const holder = a.parentElement;
        const before = clean((holder ? holder.innerText : '').split(name)[0]);
        // ...or a checklist row that names the section and calls it
        // still to do ("Qualification Details | Mandatory").
        const row = a.closest('tr');
        const status = row ? clean(row.innerText.split(name).slice(1).join(' ')) : '';
        const pendingRow = /^(mandatory|required|incomplete|not (?:yet )?completed?|to do|pending)$/i.test(status);
        if (!rx.test(before) && !pendingRow) continue;
        const r = a.getBoundingClientRect();
        if (r.width < 2 || r.height < 2) continue;
        a.setAttribute('data-eaa-hub-section', '1');
        return name;
      }
      return '';
    }
    """

    def _open_next_hub_section(self) -> bool:
        host = (urlsplit(str(self.page.url or "")).hostname or "").casefold()
        done_all = getattr(self, "_hub_sections_done", None)
        if not isinstance(done_all, dict):
            done_all = self._hub_sections_done = {}
        done = done_all.setdefault(host, [])
        try:
            name = str(self.page.evaluate(self._HUB_SECTION_JS, done) or "")
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_next_hub_section")
            return False
        if not name:
            return False
        done.append(name)
        try:
            self.page.locator('[data-eaa-hub-section="1"]').first.click(timeout=5_000)
            self.page.wait_for_load_state("domcontentloaded", timeout=15_000)
            self.page.wait_for_timeout(800)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_open_next_hub_section.click")
            return False
        print(f"      [HUB] bölüm açıldı: {name}")
        self._invalidate_dom_generation("hub section opened")
        return True

    def handle_structured_history(self) -> bool:
        """Advance legacy ATS work/education card editors deterministically.

        Taleo and similar ATSes expose an inline editor that must be saved before
        the page-level Next arrow becomes actionable.  They may also require an
        explicit "Add Education" click before those fields exist in the DOM.
        """
        self._check_cancelled()
        try:
            body = normalize_text(self.page.locator("body").inner_text(timeout=1200))
        except Exception:
            body = ""
        # WHAT WAS SAVED BEFORE THE EDITOR OPENS. Oracle removes its timeline
        # cards while an "Add Experience" editor is open; with no card in
        # view every new editor took NORTHWIND again and edara's draft held three
        # NORTHWIND jobs, no Contoso, no Fabrikam (2026-11-17). The page as it
        # stood before the editor is kept for the record choice.
        if body:
            seen = getattr(self, "_pre_editor_text", None)
            if not isinstance(seen, dict):
                seen = self._pre_editor_text = {}
            seen[str(getattr(self.page, "url", "") or "").split("#")[0]] = body
        # A row being edited names its employer/school in input.value, which
        # innerText leaves out: UltiPro's School Name held "Anadolu
        # University", the page "had no school", and "Add Education" was
        # pressed on every pass (a blank "Other" row above the real one).
        try:
            body += " " + normalize_text(str(self.page.evaluate(
                "() => [...document.querySelectorAll('input:not([type=hidden]):not([type=password]),textarea,select')]"
                ".filter(e => e.getClientRects().length)"
                ".map(e => e.tagName === 'SELECT' ? (e.selectedOptions[0] ? e.selectedOptions[0].text : '') : (e.value || ''))"
                ".join(' ')"
            ) or ""))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "handle_structured_history.values")
        # A SUMMARY HUB IS FILLED SECTION BY SECTION. CoreHR (Maynooth) shows
        # every part of the application read-only with "View/Change Details
        # for <section>" links; the hub itself has only Apply, and Apply was
        # about to send an empty application. Each section is opened once.
        if self._open_next_hub_section():
            return True

        # If a work/education editor is open and all required visible fields are
        # answered, commit the card with its local Save button.
        editor_open = False
        try:
            saves = self._row_buttons(re.compile(r"^\s*save\s*$", re.I))
            for i in range(min(saves.count(), 12)):
                self._check_cancelled()
                btn = saves.nth(i)
                if not btn.is_visible() or not btn.is_enabled():
                    continue
                # THE FORM'S OWN SAVE IS NOT AN EDITOR'S. SuccessFactors puts
                # "Save" (draft) beside "Apply"; read as a history editor it
                # was pressed every step, the page reloaded, and the run
                # looped 30 steps. An editor's Save has no final action beside it.
                try:
                    form_save = bool(btn.evaluate(
                        # The whole button bar: Belden wraps each button in two
                        # spans, "Apply" was three levels up, its draft Save was
                        # pressed and the site dropped the application (2026-12-27).
                        "el => { let p = el.parentElement;"
                        " for (let n = p, d = 0; n && d < 7; d++, n = n.parentElement) {"
                        "  if (d > 1 && n.querySelector('input:not([type=hidden]):not([type=submit]):not([type=button]),select,textarea')) break; p = n; }"
                        " const t = [...(p ? p.querySelectorAll('button,input[type=submit],a,[role=button]') : [])]"
                        "   .map(b => (b.innerText || b.value || '').trim().toLowerCase());"
                        " return t.some(x => /^(apply|submit|submit application|send|next|continue)$/.test(x)); }"
                    ))
                except Exception:
                    form_save = False
                if form_save:
                    continue
                editor_open = True
                try:
                    # The editor is the nearest box around Save that holds its
                    # fields; Hibob's Save sits in a footer reading "Cancel Save".
                    nearby = normalize_text(btn.evaluate(
                        "el => { const n0 = el.closest('section,fieldset,.form-group,.card,[class*=history],[class*=experience]');"
                        " if (n0) return n0.innerText || '';"
                        " for (let n = el.parentElement, d = 0; n && d < 8; d++, n = n.parentElement) {"
                        "  if (n.querySelectorAll('input:not([type=hidden]),select,textarea,[role=combobox],[aria-haspopup]').length >= 2) return n.innerText || ''; }"
                        " return el.parentElement ? el.parentElement.innerText || '' : ''; }"
                    ))
                except Exception:
                    nearby = ""
                if any(x in nearby for x in (
                    "employment history", "work history", "education history", "title", "company",
                    "school", "degree", "field of study", "institution", "employer",
                    "language", "proficiency",
                )):
                    # A row the engine answered is resolved whatever the box's
                    # own flag says: Hibob's unticked "Is current" is required.
                    unresolved = [
                        f for f in self.extract_fields()
                        if f.required and not f.answered
                        and not self._operation_already_accepted(f)
                        and abs(f.top - float(btn.bounding_box()["y"] if btn.bounding_box() else 0)) < 900
                    ]
                    if unresolved:
                        continue
                    btn.click()
                    self.page.wait_for_timeout(450)
                    return True
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "handle_structured_history")

        # THE EDITOR'S OWN COMMIT SITS BESIDE ITS CANCEL. Oracle names it
        # "ADD EXPERIENCE" / "ADD EDUCATION" / "ADD LANGUAGE", not Save; the
        # filled editors were left open and Submit was offered with the
        # Contoso job and the degree unsaved (CSC).
        if not editor_open:
            try:
                marked = bool(self.page.evaluate(self._EDITOR_COMMIT_JS))
                if marked:
                    commit = self.page.locator('[data-eaa-editor-commit="1"]').first
                    unresolved = [
                        f for f in self.extract_fields()
                        if f.required and not f.answered
                        and abs(f.top - float((commit.bounding_box() or {}).get("y", 0))) < 700
                    ]
                    # AN EMPTY EDITOR HAS NOTHING TO COMMIT. ITSync (Zoho) names
                    # its row button "Add More": with the record's one degree
                    # already saved, the blank row left open was "committed"
                    # every step, a new blank row opened, seven times over.
                    label = str(commit.inner_text(timeout=800) or "").strip()
                    if not unresolved and re.match(r"(?i)^\s*(\+\s*)?add\b", label):
                        try:
                            empty = bool(commit.evaluate(
                                "el => { for (let n = el.parentElement, d = 0; n && d < 8; d++, n = n.parentElement) {"
                                "  const c = [...n.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]):not([type=file]),select,textarea')];"
                                "  if (c.length >= 2) return c.every(x => !String(x.value || '').trim() || x.selectedIndex === 0); }"
                                " return false; }"
                            ))
                        except Exception:  # noqa: BLE001
                            empty = False
                        if empty:
                            unresolved = [None]  # type: ignore[list-item]
                    # Still being filled: another card opened now would drop it
                    # (UTenn: one job's card was left for the next one's).
                    if unresolved and unresolved != [None]:
                        editor_open = True
                    if not unresolved:
                        commit.click(timeout=3_000)
                        self.page.wait_for_timeout(1_200)
                        print(f"      [HISTORY-EDITOR] doldurulan satır kaydedildi: {label}")
                        obs.event("history.editor_committed", label=label[:60])
                        self._invalidate_dom_generation("history editor committed")
                        return True
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "handle_structured_history.commit")

        # A SAVED CARD THE SITE CALLS INVALID IS OPENED AND FINISHED.
        #
        # Oracle builds Education/Experience tiles from the CV and marks each
        # "Fields to fix: 2" (Degree, completed?; Responsibilities, Reason for
        # Leaving) behind a pencil icon. Nothing opened them: Submit was pressed
        # eight times against a form the server kept refusing. One editor at a
        # time; the ordered pass answers it and the Save branch above commits.
        if not editor_open and self._open_invalid_history_tile():
            return True

        # Required history section not instantiated yet -> reveal it.
        reveal_patterns = []
        # A section HEADING is not a requirement. Oracle titles its block
        # "Education History"; with the degree already saved under it, this
        # pressed "Add education" on every step and the same Anadolu row was
        # entered again and again (Nokia). The heading counts only while none
        # of the applicant's own employers / schools is on the page yet.
        profile = dict(getattr(self, "profile_data", {}) or {})

        def _names(kind: str, key: str) -> list[str]:
            return [
                normalize_text(str(row.get(key) or ""))
                for row in list(profile.get(kind) or [])
                if isinstance(row, dict) and str(row.get(key) or "").strip()
            ]

        def _section_needed(messages: tuple[str, ...], heading: str, names: list[str]) -> bool:
            if any(token in body for token in messages):
                return True
            return heading in body and not any(name and name in body for name in names)

        work_required = _section_needed((
            "additional work history is required",
            "work experience is required", "employment experience is required",
            "please add work experience", "please add employment",
        ), "employment history", _names("work_experience", "company"))
        education_required = _section_needed((
            "additional education history is required",
            "education is required", "please add education",
        ), "education history", _names("education", "school"))
        # Oracle's saved tile shows "Computer Engineering From January 2020 ...",
        # not the school: a second, wrong card was opened over it (BNY, 2026-12-26).
        if education_required and "education is required" not in body and "additional education history" not in body and any(
                name and re.search(rf"\b{re.escape(name)}\s+from\s+\w+\s+(?:19|20)\d\d\b", body)
                for name in _names("education", "major") + _names("education", "field")):
            education_required = False
        # One card per profile record at most: a site that never echoes the
        # saved name must not get an endless row of identical cards.
        reveals = self._repeatable_expand_attempts
        if work_required and int(reveals.get("reveal_work", 0) or 0) < max(1, len(_names("work_experience", "company"))):
            reveal_patterns.append(("reveal_work", re.compile(
                r"^(?:\+\s*)?add(?: another)? (?:work experience|work history|employment|employment history|experience)$",
                re.I,
            )))
        if education_required and int(reveals.get("reveal_education", 0) or 0) < max(1, len(_names("education", "school"))):
            reveal_patterns.append(("reveal_education", re.compile(
                r"^(?:\+\s*)?add(?: another)? (?:education|education history|school|degree)$",
                re.I,
            )))
        for reveal_key, rx in reveal_patterns:
            try:
                loc = self._row_buttons(rx)
                for i in range(min(loc.count(), 6)):
                    self._check_cancelled()
                    btn = loc.nth(i)
                    if btn.is_visible() and btn.is_enabled():
                        btn.click()
                        print(f"      [COLLECTION] {reveal_key}: bölüm boş göründü, satır açıldı")
                        reveals[reveal_key] = int(reveals.get(reveal_key, 0) or 0) + 1
                        self.page.wait_for_timeout(450)
                        return True
            except Exception:
                continue

        # V95 PROFILE-DRIVEN EDUCATION COLLECTION. Open one locally-owned
        # education card only when the canonical row is not already visible or
        # rendered as a saved card. Oracle/Siemens often pre-populate history
        # from the uploaded CV; in that state an always-visible "Add another"
        # button must not create duplicates.
        education_rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("education") or [])
            if isinstance(row, dict) and str(row.get("school") or "").strip()
        ]
        education_attempt = int(self._repeatable_expand_attempts.get("education", 0) or 0)
        # THE PAGE REMEMBERS WHAT IT WAS GIVEN. A rebuilt engine (rescue,
        # resume) starts with no attempts; Bending Spoons' degree editor saved
        # its row as a card with no inputs, and the next engine opened a second
        # editor and added the Bachelor twice. The count lives on the document.
        try:
            education_attempt = max(education_attempt, int(self.page.evaluate("() => window.__eaaEducationOpened || 0") or 0))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "handle_structured_history.page_count")
        education_limit = min(len(education_rows), 3)
        if education_rows and education_attempt < education_limit:
            known_schools = [normalize_text(str(row.get("school") or "")) for row in education_rows]
            # input.value is absent from innerText: Sanofi's School box held
            # "Anadolu University" and a second, duplicate row was opened.
            try:
                typed_values = " ".join(
                    normalize_text(str(item.value or "")) for item in self.extract_fields()
                    if str(item.value or "").strip() and item.kind in {"text", "combobox", "select"}
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "handle_structured_history.education_values")
                typed_values = ""
            # A school box already answered counts as that record's row even
            # when the list could only offer "Other" (Greenhouse: Anadolu is
            # not listed; a second, empty education row was opened).
            try:
                answered_schools = sum(
                    1 for item in self.extract_fields()
                    if str(item.value or "").strip()
                    and re.search(r"\b(school|university|institution|college|okul|universit)", normalize_text(item.label))
                )
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "handle_structured_history.answered_schools")
                answered_schools = 0
            # THE SECTION'S OWN BOX DECIDES. Revolut asks "the university you
            # graduated from" as a screening question AND has an empty
            # "Education  + Add" section; the answered question counted as the
            # education row and Add was never pressed. When the section's Add
            # is on the page, only the text inside that section counts.
            section_text = ""
            try:
                self._scope = self._select_scope()
                if self._mark_section_add_button("education"):
                    section_text = normalize_text(str(self._scope.locator(
                        '[data-eaa-repeat-add="education"]'
                    ).first.evaluate(
                        # A row being EDITED holds its school in input.value,
                        # which innerText leaves out (UltiPro: "Anadolu
                        # University" in School Name, a blank row added anyway).
                        "el => { const withValues = n => (n.innerText || '') + ' ' + [...n.querySelectorAll('input:not([type=hidden]),textarea,select')]"
                        " .map(i => i.tagName === 'SELECT' ? (i.selectedOptions[0] ? i.selectedOptions[0].text : '') : (i.value || '')).join(' ');"
                        " let n = el.parentElement; for (let i = 0; n && i < 4; i++, n = n.parentElement) {"
                        " if ((n.innerText || '').length > 60) return withValues(n); } return el.parentElement ? withValues(el.parentElement) : ''; }"
                    ) or ""))
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "handle_structured_history.education_section")
                section_text = ""
            if section_text:
                in_section = all(name and name in section_text for name in known_schools)
                # A school box that belongs to an education ROW and already
                # names the school is that row (UltiPro: the section header
                # held "Education +" only, the filled row sat below it, and a
                # blank "Other" row was added above Anadolu). "Other" in such a
                # box is the school the list does not offer: Greenhouse got a
                # second, empty education row for it (2026-12-26).
                try:
                    row_schools = sum(
                        1 for item in self.extract_fields()
                        if str(item.value or "").strip()
                        and (normalize_text(str(item.value)) in known_schools or (
                            re.match(r"other\b|(?:my )?(?:school|university|institution)?\s*(?:is )?not (?:listed|in (?:the )?list)",
                                     normalize_text(str(item.value)))
                            and re.search(r"\b(?:school|university|institution|college)\b", normalize_text(item.label))))
                        and self._editor_kind(item) == "education"
                    )
                except Exception as _obs_exc:  # noqa: BLE001
                    obs.swallowed(_obs_exc, "handle_structured_history.row_schools")
                    row_schools = 0
                skip_education = (
                    in_section or row_schools >= len(education_rows)
                    or self._repeat_rows_shown("education") >= len(education_rows)
                )
            else:
                skip_education = (
                    known_schools and all(name and (name in body or name in typed_values) for name in known_schools)
                ) or self._repeat_rows_shown("education") >= len(education_rows) or answered_schools >= len(education_rows)
            if skip_education:
                self._repeatable_expand_attempts["education"] = education_limit
            else:
                try:
                    visible_fields = self.extract_fields()
                    # The page's own editor counts, whatever the classifier
                    # makes of its labels (repeat_rows._editor_kind).
                    open_education_editor = any(
                        (
                            classify_intent(
                                item.label, item.context_text,
                                kind=item.kind, options=list(item.options or []),
                            ).startswith("EDUCATION_HISTORY_")
                            or self._editor_kind(item) == "education"
                        )
                        and not self._field_effectively_answered(item)
                        for item in visible_fields
                    )
                except Exception:
                    open_education_editor = False
                if not open_education_editor:
                    opened = False
                    try:
                        button = self._row_buttons(
                            re.compile(
                                r"^(?:\+\s*)?add(?: another)? (?:education|education history|school|degree)$",
                                re.I,
                            ),
                        ).first
                        if button.count() and button.is_visible(timeout=300) and button.is_enabled(timeout=300):
                            button.click()
                            self.page.wait_for_timeout(450)
                            opened = True
                    except Exception as _obs_exc:
                        obs.swallowed(_obs_exc, "handle_structured_history")
                    if not opened:
                        # Workday's button says only "Add". The named matcher
                        # above finds nothing, so the degree was never entered
                        # on a form that warns in bold that an unreviewed
                        # profile loses the opportunity.
                        self._scope = self._select_scope()
                        opened = (
                            self._mark_section_add_button("education")
                            and self._click_section_add_button("education")
                        )
                    if opened:
                        self._repeatable_expand_attempts["education"] = education_attempt + 1
                        try:
                            self.page.evaluate(f"() => {{ window.__eaaEducationOpened = {education_attempt + 1}; }}")
                        except Exception as _obs_exc:  # noqa: BLE001
                            obs.swallowed(_obs_exc, "handle_structured_history.page_mark")
                        self._invalidate_dom_generation("education row opened")
                        print(
                            f"      [COLLECTION] education row opened: "
                            f"{education_attempt + 1}/{education_limit}"
                        )
                        return True

        # V91 PROFILE-DRIVEN WORK COLLECTION. Modern career pages may expose a
        # bare "Add" button under Work Experience even when no validation text
        # says the section is required. Expand only that locally-owned button,
        # one row at a time, while canonical CV rows remain. Never click a
        # document-wide Add or an Education/Add-another control.
        profile_rows = [
            row for row in list((dict(getattr(self, "profile_data", {}) or {})).get("work_experience") or [])
            if isinstance(row, dict) and str(row.get("company") or "").strip()
        ]
        work_attempt = int(self._repeatable_expand_attempts.get("work_history", 0) or 0)
        known_companies = [normalize_text(str(row.get("company") or "")) for row in profile_rows]
        visible_fields = self.extract_fields()
        employer_fields = [field for field in visible_fields if classify_intent(
            field.label, field.context_text, kind=field.kind, options=list(field.options or []),
        ) == "WORK_HISTORY_EMPLOYER"]
        represented = [normalize_text(field.value) for field in employer_fields if field.value]
        # input.value is absent from innerText. Count the actual editor values
        # as well as saved cards, otherwise inline collections keep adding rows.
        all_present = bool(known_companies) and all(
            represented.count(name) >= known_companies.count(name)
            or (not employer_fields and self._record_shown("work_experience", row, body))
            for name, row in zip(known_companies, profile_rows)
        )
        if all_present:
            return False
        # ROWS ON THE PAGE ARE ROWS, WHATEVER THEIR LABELS SAY. Breezy's
        # parser drew three work rows whose "Company" the classifier did not
        # call an employer; "Add Position" was pressed three more times, each
        # new row deleted as surplus, five steps spent, one blank row sent.
        # ...UNLESS THE CARDS NAME ONE EMPLOYER AND MISS ANOTHER. Oracle's
        # timeline held NORTHWIND three times: three rows, so "enough", while
        # Contoso and Fabrikam were never added (edara, 2026-11-17).
        names_missing = bool(known_companies) and any(n and n in body for n in known_companies)             and any(n and n not in body and n not in represented for n in known_companies)
        if profile_rows and self._repeat_rows_shown("work_experience") >= len(profile_rows) and not names_missing:
            return False
        if not profile_rows or work_attempt >= len(profile_rows):
            return False
        try:
            # ORACLE'S "Employer Name" EDITOR WAS INVISIBLE HERE. The
            # classifier did not call its labels work history, so the editor
            # read as closed and "Add" was pressed again (rows 1/3, 2/3 opened
            # empty). The page's own editor shape counts too.
            open_work_editor = any(
                (
                    (
                        classify_intent(
                            field.label, field.context_text,
                            kind=field.kind, options=list(field.options or []),
                        ).startswith("WORK_HISTORY_")
                        and (field.required or self._repeatable_work_history_answer(visible_fields, field) is not None)
                    )
                    or self._editor_kind(field) == "work_experience"
                )
                and not self._field_effectively_answered(field)
                # An unticked "I currently work here" is the answer No, not
                # an editor waiting for input (Sanofi: rows 2 and 3 were
                # never opened).
                and field.kind not in {"checkbox", "radio"}
                for field in visible_fields
            )
            if open_work_editor:
                return False
        except Exception as _obs_exc:
            obs.swallowed(_obs_exc, "handle_structured_history")
        # The same heading walk that now opens Education and Languages: this
        # section proved it works on a live Workday form, and the other two
        # had their own weaker matchers that found nothing.
        if not self._mark_section_add_button("work_history"):
            return False
        if not self._click_section_add_button("work_history"):
            return False
        self._repeatable_expand_attempts["work_history"] = work_attempt + 1
        self._invalidate_dom_generation("work-history row opened")
        print(
            f"      [COLLECTION] work-history row opened: "
            f"{work_attempt + 1}/{len(profile_rows)}"
        )
        return True
