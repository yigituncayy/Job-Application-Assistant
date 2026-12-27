from __future__ import annotations

import copy
import re
from dataclasses import replace
from datetime import date
from pathlib import Path, PurePath
from typing import Any, Callable
from urllib.parse import urlsplit

from playwright.sync_api import Frame, Locator, Page

# 512 remembered patterns are not enough: one form recompiled 20,164 times.
re._MAXCACHE = max(getattr(re, "_MAXCACHE", 512), 8192)

from ..answer_engine import AnswerEngine
from ..ai.form_agent_v2 import (
    STRUCTURED_KINDS,
    action_compatible,
    classify_intent,
    is_boolean_intent,
    dependency_hint,
    language_level_option,
    level_is_fluent,
    looks_like_degree_options,
    looks_like_salutation_options,
    not_applicable_option,
    plan_from_profile_object,
    refers_to_prior_employment,
    semantic_compatible,
)
from ..database import Database
from ..action_words import forward_alternation
from ..exceptions import ManualCheckpoint, SkipCurrentJob
from ..models import AnswerRequest, DetectedField, FileBundle, JobContext
from ..pdf_writer import pdf_rendition
from ..utils import (
    canonical_country_option,
    distinctive_tokens as _distinctive_tokens,
    find_option,
    looks_like_country_option_list,
    normalize_text,
    semantic_search_terms,
    semantically_equivalent,
    stable_hash,
)
from .... import obs

Scope = Page | Frame



#: ``local_engine/js``, one level ABOVE this package.  The scripts are shared
#: with the ATS adapters and the probes, so they did not move when the engine
#: became a package -- and anchoring on ``parent`` alone silently pointed at a
#: ``form_engine/js`` directory that does not exist.
_JS_DIR = Path(__file__).resolve().parent.parent / "js"
_JS_CACHE: dict[str, str] = {}


def _browser_script(name: str) -> str:
    """Load a page script from ``local_engine/js`` (read once, then cached).

    These scripts used to live as multi-thousand-line string literals inside
    this module. As plain .js files they can be linted, diffed and reviewed
    like the code they are -- which matters, because every field-detection
    defect this project has shipped lived in exactly that script.
    """
    cached = _JS_CACHE.get(name)
    if cached is None:
        cached = (_JS_DIR / name).read_text(encoding="utf-8")
        _JS_CACHE[name] = cached
    return cached


#: The only intents allowed to write into a cover-letter box.
COVER_LETTER_INTENTS = frozenset({
    "COVER_LETTER", "MOTIVATION_LETTER", "WHY_THIS_ROLE", "WHY_THIS_COMPANY",
    "ADDITIONAL_INFORMATION", "FREE_TEXT_COVER_LETTER",
})


#: Countries that write a date month-first. Everywhere else the fallback below
#: stays day-first, which is what it has always been.
_MONTH_FIRST_COUNTRIES = frozenset({"united states", "canada"})
#: Where a date is written 15.01.2000. helixjobs (Hamburg) refused 15/01/2000.
_DOTTED_DATE_COUNTRIES = frozenset({
    "germany", "austria", "switzerland", "liechtenstein", "czechia", "slovakia",
    "poland", "norway", "finland", "denmark", "estonia", "latvia", "croatia",
    "slovenia", "serbia", "bosnia and herzegovina", "montenegro", "north macedonia",
    "bulgaria", "romania", "russia", "ukraine", "belarus", "turkiye", "iceland",
})


#: A written date mask names its parts in the page's own language: gg-mm-aaaa
#: (Italian), jj/mm/aaaa (French), tt.mm.jjjj (German), dd/mm/yyyy (English).
#: Reading the mask is what tells apart the ORDER and the SEPARATOR the control
#: will accept -- InRecruiting's birthday box says "gg-mm-aaaa", was handed
#: 15/01/2000 by the day-first fallback, and cleared itself.
# A lookahead, so matches overlap: in "Desired Start Date d MMM yyyy" the
# first triple is "date d mmm" (not a mask) and would otherwise swallow it.
_DATE_MASK_RX = re.compile(
    r"(?=(?<![a-z])([a-z]{1,4})\s*([./,-]|\s)\s*([a-z]{1,4})\s*([./,-]|\s)\s*([a-z]{1,4})(?![a-z]))"
)
_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_MONTH_FULL = ("January", "February", "March", "April", "May", "June", "July",
               "August", "September", "October", "November", "December")


def render_date_mask(hint: str, yyyy: str, mm: str, dd: str) -> str | None:
    """Write a date the way its mask spells each part, or None without one.

    UI5 (SuccessFactors) shows "d MMM yyyy": a space separator and the
    month as a name. "15/01/2000" was refused there, Date of birth stayed
    empty and the step went to a human. Numeric masks keep the old path.
    """
    for match in _DATE_MASK_RX.finditer(str(hint or "").casefold()):
        if match.group(2) != match.group(4) and {match.group(2), match.group(4)} - {" ", ","}:
            continue
        tokens = [match.group(1), match.group(3), match.group(5)]
        if not any(token in {"mmm", "mmmm"} for token in tokens):
            continue
        out = []
        for token in tokens:
            if token in _MASK_YEAR_TOKENS:
                out.append(yyyy[-2:] if len(token) == 2 else yyyy)
            elif token in _MASK_MONTH_TOKENS:
                month = int(mm)
                out.append({"mmm": _MONTH_ABBR, "mmmm": _MONTH_FULL}.get(token, ())[month - 1]
                           if token in {"mmm", "mmmm"} else (str(month) if token == "m" else mm))
            elif token in _MASK_DAY_TOKENS:
                out.append(str(int(dd)) if len(token) == 1 else dd)
            else:
                out = []
                break
        if len(out) == 3:
            # "MMM d, yyyy" (UI5 en-US): each separator as written, a comma with its space.
            seps = [", " if s == "," else s for s in (match.group(2), match.group(4))]
            return out[0] + seps[0] + out[1] + seps[1] + out[2]
    return None
_MASK_DAY_TOKENS = frozenset({"d", "dd", "g", "gg", "t", "tt", "j", "jj"})
_MASK_MONTH_TOKENS = frozenset({"m", "mm", "mmm", "mmmm"})
_MASK_YEAR_TOKENS = frozenset({"yy", "yyy", "yyyy", "aa", "aaaa", "jjjj", "rrrr"})


_DATE_EXAMPLE_RX = re.compile(
    r"(?:zum beispiel|z\.\s*b\.|beispiel|e\.\s*g\.|example|for instance|format|par exemple|"
    r"ad esempio|por ejemplo|bijvoorbeeld|örneğin|ornegin)\s*:?\s*"
    r"(\d{1,4})([./-])(\d{1,2})\2(\d{1,4})",
    re.I,
)


def date_mask(hint: str) -> tuple[str, str] | None:
    """Return ``("dmy"|"mdy"|"ymd", separator)`` for a date mask in any language.

    ``jj`` is the day in French and the year in German; the token that names
    the year is decided first, so ``jj/mm/aaaa`` and ``tt.mm.jjjj`` both read
    correctly. Returns None when the text carries no mask at all.

    A worked EXAMPLE is a mask too: helixjobs writes "Zum Beispiel:
    01.10.2026" under Geburtsdatum and refused "15/01/2000" with "Bitte gib
    ein gültiges Datum im Format 01.10.2026 ein."
    """
    found = _date_mask_tokens(hint)
    if found:
        return found
    # A PLACEHOLDER THAT IS A DATE IS ITS OWN EXAMPLE. Heyflow's start-date box
    # shows "31.05.2022" with no "e.g."; the ISO answer went into its digit
    # mask as "20.02.6100".
    bare = re.match(r"\s*(\d{1,4})([./-])(\d{1,2})\2(\d{1,4})\b", str(hint or ""))
    examples = [bare] if bare else []
    examples += list(_DATE_EXAMPLE_RX.finditer(str(hint or "")))
    for example in examples:
        first, separator, middle, last = example.groups()
        if len(first) == 4:
            return "ymd", separator
        if len(last) != 4:
            continue
        a, b = int(first), int(middle)
        if a > 12 and b <= 12:
            return "dmy", separator
        if b > 12 and a <= 12:
            return "mdy", separator
        if separator == ".":
            # A dotted date is day-first wherever it is written that way.
            return "dmy", separator
    return None


def _date_mask_tokens(hint: str) -> tuple[str, str] | None:
    for match in _DATE_MASK_RX.finditer(str(hint or "").casefold()):
        if match.group(2) != match.group(4) and {match.group(2), match.group(4)} - {" ", ","}:
            continue
        tokens = [match.group(1), match.group(3), match.group(5)]
        roles = []
        for token in tokens:
            if token in _MASK_MONTH_TOKENS:
                roles.append("m")
            elif token in _MASK_YEAR_TOKENS:
                roles.append("y")
            elif token in _MASK_DAY_TOKENS:
                roles.append("d")
            else:
                roles.append("")
        order = "".join(roles)
        if sorted(order) == ["d", "m", "y"]:
            return order, match.group(2)
    return None


def _birth_date_part(dom_id: str) -> str:
    """A split control explicitly owned by DOB, never a generic Month/Year."""
    compact = re.sub(r"[^a-z]", "", str(dom_id or "").lower())
    match = re.search(r"(?:birthdate|dateofbirth|dob)(day|month|year)$", compact)
    return match.group(1) if match else ""


def _format_birth_date_for_field(value: str, field, location: str = "") -> str:
    """Format canonical YYYY-MM-DD DOB for the current control.

    The hint is read from the LABEL as well as the placeholder, because an
    American form usually writes the format in its label -- "Date of Birth
    (MM/DD/YYYY)" -- and leaves the input bare. Without that, 15/01/2000 goes
    into a month-first field, where month 19 is either rejected outright or,
    worse, silently accepted as a different date.

    With no hint at all, the role's own country decides.
    """
    if not value:
        return value
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(value).strip())
    if not m:
        return value
    yyyy, mm, dd = m.groups()
    part = _birth_date_part(getattr(field, "dom_id", ""))
    if part:
        number = {"day": int(dd), "month": int(mm), "year": int(yyyy)}[part]
        options = list(getattr(field, "options", []) or [])
        if options:
            for option in options:
                clean = str(option).strip().lower()
                if (clean.isdigit() and int(clean) == number) or (
                    part == "month" and clean in _MONTH_NAMES[number]
                ):
                    return str(option)
            return ""
        return str(number)
    input_type = str(getattr(field, "input_type", "") or "").lower()
    # ONLY A NATIVE DATE INPUT IS OWED ISO.
    #
    # `kind == "date"` is this engine's CLASSIFICATION, and it is given to any
    # text box whose label writes a date format -- which is precisely the box
    # that needs the format converted. Returning ISO for it put 2000-01-15
    # into Infoniqa's "Birthday (MM/DD/YYYY)", the site answered "Date of
    # birth must be a valid date", and Next stayed blocked on an otherwise
    # complete form. The browser's own type=date is the one control that
    # requires ISO, and it says so itself.
    if input_type == "date":
        return f"{yyyy}-{mm}-{dd}"
    hint = " ".join(
        str(getattr(field, name, "") or "")
        for name in ("placeholder", "label", "context_text", "format_hint", "error")
    ).lower()
    named = render_date_mask(hint, yyyy, mm, dd)
    if named:
        return named
    mask = date_mask(hint)
    if mask:
        order, separator = mask
        parts = {"d": dd, "m": mm, "y": yyyy}
        return separator.join(parts[part] for part in order)
    try:
        from app.country_pay import country_of

        country = country_of(location)
        if country in _MONTH_FIRST_COUNTRIES:
            return f"{mm}/{dd}/{yyyy}"
        if country in _DOTTED_DATE_COUNTRIES:
            return f"{dd}.{mm}.{yyyy}"
    except Exception as _obs_exc:
        obs.swallowed(_obs_exc, "birth_date_country_format")
    return f"{dd}/{mm}/{yyyy}"


#: Month names the CV rows are written in, and the ones an ATS is likely to
#: echo back. Index 0 is unused so the list reads 1..12.
_MONTH_NAMES: tuple[tuple[str, ...], ...] = (
    (),
    ("january", "jan", "januar", "ocak", "enero", "janvier", "gennaio", "januari"),
    ("february", "feb", "februar", "subat", "şubat", "febrero", "fevrier", "febbraio", "februari"),
    ("march", "mar", "marz", "märz", "mrz", "mart", "marzo", "mars"),
    ("april", "apr", "nisan", "abril", "avril", "aprile"),
    ("may", "mai", "mayis", "mayıs", "mayo", "maggio", "mei"),
    ("june", "jun", "juni", "haziran", "junio", "juin", "giugno"),
    ("july", "jul", "juli", "temmuz", "julio", "juillet", "luglio"),
    ("august", "aug", "agustos", "ağustos", "agosto", "aout", "août", "augustus"),
    ("september", "sep", "sept", "eylul", "eylül", "septiembre", "septembre", "settembre"),
    ("october", "oct", "okt", "oktober", "ekim", "octubre", "octobre", "ottobre"),
    ("november", "nov", "kasim", "kasım", "noviembre", "novembre"),
    ("december", "dec", "dez", "dezember", "aralik", "aralık", "diciembre", "decembre", "dicembre"),
)


def _parse_history_date(value: str) -> tuple[int, int, int] | None:
    """(year, month, day) from any shape a CV row is written in.

    Month and day are 0 when the source did not say. The profile writes
    "April 2025" for employment and "01/01/2020" for education, and an ATS
    asks for whichever shape it likes.
    """
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if not text:
        return None
    iso = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        return int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
    dmy = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text)
    if dmy:
        first, second, year = int(dmy.group(1)), int(dmy.group(2)), int(dmy.group(3))
        # DD/MM/YYYY unless the first number can only be a month.
        if first > 12:
            return year, second, first
        if second > 12:
            return year, first, second
        return year, second, first
    my = re.fullmatch(r"(\d{1,2})[/.\-](\d{4})", text)
    if my:
        return int(my.group(2)), int(my.group(1)), 0
    ym = re.fullmatch(r"(\d{4})[/.\-](\d{1,2})", text)
    if ym:
        return int(ym.group(1)), int(ym.group(2)), 0
    year_only = re.fullmatch(r"(\d{4})", text)
    if year_only:
        return int(year_only.group(1)), 0, 0
    lowered = normalize_text(text)
    year_match = re.search(r"\b((?:19|20)\d{2})\b", lowered)
    if not year_match:
        return None
    year = int(year_match.group(1))
    for index, names in enumerate(_MONTH_NAMES):
        if index and any(re.search(rf"(?:^|\s){name}", lowered) for name in names):
            return year, index, 0
    return year, 0, 0


#: _MONTH_NAMES as normalize_text() writes them, for comparing option text.
_MONTH_KEYS: tuple[frozenset[str], ...] = tuple(
    frozenset(normalize_text(name) for name in names) for names in _MONTH_NAMES
)


def _option_names_month(option: str, month: int) -> bool:
    """Is this option's text calendar month ``month`` (1..12) and nothing else?

    Sites spell a month their own way: "07", "7", "Luglio", "Lug", "Jul.",
    "07 - Luglio". A word counts when it is at least three letters of a name
    _MONTH_NAMES knows for that month -- "Lug" is luglio, "Ott" ottobre, "Şub"
    şubat -- so the abbreviations need no second table. Every word must name
    the month: "1 - Account Manager" is not January.
    """
    tokens = re.findall(r"[^\W_]+", normalize_text(option))
    if not tokens:
        return False
    for token in tokens:
        if token.isdigit():
            if int(token) != month:
                return False
        elif len(token) < 3 or not any(
            name.startswith(token) for name in _MONTH_KEYS[month]
        ):
            return False
    return True


def _date_part_of_options(options) -> str:
    """"day" / "month" / "year" when a list's OPTIONS are one part of a date.

    reteinformaticalavoro writes a birth date as three selects: Giorno 01-31,
    Mese Gen..Dic, Anno 2025..1955. Their labels are unreliable -- the year
    took the uploaded CV's name from a neighbour -- but their options are not.
    One leading placeholder ("Giorno", "Mese", "Anno") is allowed; every other
    option must be the part itself, in order for days and months.
    """
    values = [str(option or "").strip() for option in options or []]
    values = [value for value in values if value]

    def part(items: list[str]) -> str:
        if len(items) == 12 and all(
            _option_names_month(item, month) for month, item in enumerate(items, 1)
        ):
            return "month"
        if not items or not all(re.fullmatch(r"\d{1,4}", item) for item in items):
            return ""
        numbers = [int(item) for item in items]
        if 28 <= len(items) <= 31 and numbers == list(range(1, len(items) + 1)):
            return "day"
        if len(items) >= 5 and all(
            len(item) == 4 and 1900 <= number <= 2100
            for item, number in zip(items, numbers)
        ):
            return "year"
        return ""

    return part(values) or part(values[1:])


def _date_part_option(options, part: str, stored: str) -> str | None:
    """The site's own option for one part of a recorded date, or None.

    A birth date is a record: it is copied, never estimated. A record that
    does not state the part, or a list that does not offer it (a year the
    site's range stops short of), leaves the control to the applicant.
    """
    parsed = _parse_history_date(stored)
    if not parsed:
        return None
    wanted = dict(zip(("year", "month", "day"), parsed)).get(part) or 0
    if not wanted:
        return None
    for option in options or []:
        text = str(option or "").strip()
        if part == "month":
            if _option_names_month(text, wanted):
                return text
        elif re.fullmatch(r"\d{1,4}", text) and int(text) == wanted:
            return text
    return None


def _same_calendar_date(current: str, expected: str) -> bool:
    """Do two written dates name the same day?

    A date control answers in ITS OWN format. Ashby's picker was given
    2026-09-03 and re-rendered "09/03/2026" on blur; compared as strings that
    is a mismatch, so a field that had been filled correctly was reported
    empty and a required control ended the application.

    "09/03/2026" is 3 September read one way and 9 March read the other, and
    nothing in the DOM says which. Both readings are accepted, because this
    is confirming a value we have just written rather than deciding one: the
    only question is whether the widget kept what it was given.

    A component the source did not state is a wildcard, so a month-only
    control reporting "09/2026" still confirms a day in September 2026.
    """
    want = _parse_history_date(expected)
    if not want:
        return False
    candidates: list[tuple[int, int, int]] = []
    got = _parse_history_date(current)
    if got:
        candidates.append(got)
    swapped = re.fullmatch(
        r"\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\s*", str(current or "")
    )
    if swapped:
        first, second, year = (int(part) for part in swapped.groups())
        if first <= 12 and second <= 12:
            candidates.append((year, first, second))
    # A TWO-DIGIT YEAR is the picker's own format (jQuery UI "dd-mm-y"):
    # UniCredit showed "15-01-00" for 2000-01-15 and the birth date was
    # reported unwritten. The century is the one we wrote.
    short = re.fullmatch(r"\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2})\s*", str(current or ""))
    if short and want[0]:
        first, second, yy = (int(part) for part in short.groups())
        if yy == want[0] % 100:
            candidates.append((want[0], second, first))
            if first <= 12:
                candidates.append((want[0], first, second))
    for candidate in candidates:
        if all(
            left == 0 or right == 0 or left == right
            for left, right in zip(candidate, want)
        ):
            return True
    return False


def _same_amount(current: str, expected: str) -> bool:
    """Is ``current`` the plain number ``expected``, written in a locale format?

    SuccessFactors' "Gehaltsvorstellung" took 44000 and showed "44.000,00".
    Compared as text that is a different value: the field was written twice
    more, reported "alan dolu/seçili görünmedi" and marked unrecoverable while
    the page showed exactly the salary it was given.
    """
    if not re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", str(expected or "")):
        return False
    shown = re.sub(r"[\s  '€$£₺]|eur|usd|try|chf", "", str(current or ""), flags=re.I)
    if not re.fullmatch(r"\d{1,3}(?:[.,]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?", shown):
        return False
    last = max(shown.rfind("."), shown.rfind(","))
    if last >= 0 and len(shown) - last - 1 in (1, 2):
        whole, fraction = shown[:last], shown[last + 1:]
    else:
        whole, fraction = shown, ""
    try:
        value = float(re.sub(r"[.,]", "", whole) + ("." + fraction if fraction else ""))
        wanted = float(str(expected).strip().replace(",", "."))
    except ValueError:
        return False
    return abs(value - wanted) < 1e-6


def _format_history_date_for_field(value: str, field) -> str:
    """Reshape a CV date to the shape THIS control asks for.

    A Workday education card asks "From (YYYY)" and an employment card asks
    "From (MM/YYYY)". Handing either the stored "01/01/2020" or "April 2025"
    fails their validation, and the row is then reported as incomplete on a
    page that says an unreviewed profile loses the opportunity.
    """
    parsed = _parse_history_date(value)
    if not parsed:
        return str(value or "")
    year, month, day = parsed
    kind = str(getattr(field, "kind", "") or "").casefold()
    input_type = str(getattr(field, "input_type", "") or "").casefold()
    # THE BOX'S OWN MASK OUTRANKS ITS WIDGET. Workable's react-datepicker box
    # is a text input that paints "MM/YYYY"; the ISO date was dropped twice on
    # every row (D-ploy, Datacom, 2026-12-12). Only a native date input
    # (which paints no mask) must have ISO.
    masked = re.search(r"(?i)\b(?:mm\s*[/.\-]\s*(?:dd\s*[/.\-]\s*)?yy|dd\s*[/.\-]\s*mm|yyyy\s*[/.\-]\s*mm)",
                       str(getattr(field, "placeholder", "") or ""))
    # ...and a box that paints only "YYYY" takes the year alone (Phenom's
    # education dates went red on "2020-01-01", 2026-12-25).
    if input_type != "date" and re.fullmatch(
            r"(?i)\W*(?:yyyy|jjjj|aaaa)\W*", str(getattr(field, "placeholder", "") or "")):
        return f"{year:04d}"
    if (kind == "date" or input_type == "date") and not masked:
        return f"{year:04d}-{month or 1:02d}-{day or 1:02d}"
    # A MASK THAT NAMES THE MONTH ("From Date MMM d, yyyy", SuccessFactors
    # UI5, Hydro 2026-11-28) takes the whole date; read as "yyyy" alone it
    # got "2023" and the widget refused it.
    raw = " ".join(str(getattr(field, name, "") or "") for name in ("label", "placeholder", "error"))
    named = render_date_mask(raw, f"{year:04d}", f"{month or 1:02d}", f"{day or 1:02d}")
    # A shadow box carries its placeholder in the context only: Turner's row
    # dates got "2025" and stood red (SuccessFactors, 2026-12-27).
    if not named and not re.search(r"(?i)yyyy|jjjj|aaaa", raw):
        named = render_date_mask(str(getattr(field, "context_text", "") or "")[:400],
                                 f"{year:04d}", f"{month or 1:02d}", f"{day or 1:02d}")
    if named:
        return named
    hint = normalize_text(" ".join(
        str(getattr(field, name, "") or "")
        # The control's own validation message names the shape too:
        # Cornerstone's Start Date has no placeholder and answers "April 2025"
        # with "Please enter a valid date in the format of mm/yyyy".
        for name in ("label", "placeholder", "error", "context_text")
    ))
    if re.search(r"\bdd\s*[/.\-]\s*mm\s*[/.\-]\s*yyyy\b", hint):
        return f"{day or 1:02d}/{month or 1:02d}/{year:04d}"
    if re.search(r"\bmm\s*[/.\-]\s*dd\s*[/.\-]\s*yyyy\b", hint):
        return f"{month or 1:02d}/{day or 1:02d}/{year:04d}"
    # Two-digit years: DCU (CoreHR) "Start Date (DD/MM/YY)" got "04/2025" from
    # the mm/yy rule below (2026-12-11).
    if re.search(r"\bdd\s*[/.\-]\s*mm\s*[/.\-]\s*yy\b", hint):
        return f"{day or 1:02d}/{month or 1:02d}/{year % 100:02d}"
    if re.search(r"\bmm\s*[/.\-]\s*dd\s*[/.\-]\s*yy\b", hint):
        return f"{month or 1:02d}/{day or 1:02d}/{year % 100:02d}"
    if re.search(r"\bmm\s*[/.\-]\s*yyyy\b", hint) or re.search(r"\bmm\s*[/.\-]\s*yy\b", hint):
        return f"{month or 1:02d}/{year:04d}"
    if re.search(r"\byyyy\s*[/.\-]\s*mm\b", hint):
        return f"{year:04d}-{month or 1:02d}"
    if re.search(r"\byyyy\b", hint) and not re.search(r"\bmm\b", hint):
        return f"{year:04d}"
    return str(value or "")


class _FieldUnrecoverable(Exception):
    """Internal signal: a single field could not be filled after retrying.

    Never leaves this module uncaught -- fill_visible_form turns it into
    either a skip (optional field) or a ManualCheckpoint (required field),
    both of which are handled by the existing job-recovery flow instead of
    killing the run.
    """


#: A <select> that offers nothing but its own placeholder. Written out
#: without the `x` flag, which JavaScript does not have.
_EMPTY_SELECT_JS = r"""
el => {
  if (String(el.tagName || '').toLowerCase() !== 'select') return false;
  const placeholder = new RegExp(
    '^[\\s\\-\u2013\u2014]*(select|select one|choose|choose one|please select'
    + '|pick one|none|bitte auswahlen|bitte ausw\u00e4hlen|seciniz|se\u00e7iniz'
    + '|selecteer|seleccione|selezionare|choisir|s\u00e9lectionner)'
    + '[\\s\\-\u2013\u2014.:]*$', 'i');
  const real = [...(el.options || [])].filter(o => {
    const t = String(o.textContent || '').replace(/\s+/g, ' ').trim();
    const v = String(o.value || '').trim();
    if (!t && !v) return false;
    return !placeholder.test(t);
  });
  return real.length === 0;
}
"""


#: Answers the pre-submit truth sweep corrected, by question (label + options).
#: CNRL (Oracle, 2026-11-18): "Are you able to provide proof of your education
#: and certifications?" -- the fill wrote No, the sweep wrote Yes, the next
#: pass wrote No again; five minutes of ping-pong until the job budget ended
#: it. A correction made against the record holds for every later write.
TRUTH_OVERRIDES: dict[str, str] = {}


def truth_key(label: Any, options: Any) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(label or "").casefold()).strip()
    opts = "|".join(sorted(re.sub(r"\s+", " ", str(o)).strip().casefold() for o in (options or []) if str(o).strip()))
    return f"{text}#{opts}"
