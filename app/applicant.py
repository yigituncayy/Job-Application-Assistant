"""Who is applying -- read from the applicant's own files, never from the code.

Every personal fact the engines use (home country, dial code, citizenship,
degree, employers, licences, languages, how years are reported ...) is read
here from ``app/external/profile.json``. The code holds rules; the person is
data. Another applicant installs the project by filling in that file.

``APPLICANT_PROFILE`` in the environment points at another file (the test
suite uses it to run the same rules for different people).
"""

from __future__ import annotations

import functools
import json
import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "app" / "external" / "profile.json"
COUNTRY_TABLE = ROOT / "app" / "defaults" / "countries.json"

_LOCK = threading.RLock()
_CACHE: dict[str, Any] = {"key": None, "data": {}}


def fold(value: Any) -> str:
    """Accent-free lowercase words."""
    raw = unicodedata.normalize("NFKD", str(value or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.casefold().replace("ı", "i")
    return re.sub(r"\s+", " ", re.sub(r"[^\w+]+|_", " ", raw)).strip()


# --------------------------------------------------------------- the profile


def profile_path() -> Path:
    return Path(os.environ.get("APPLICANT_PROFILE") or PROFILE_PATH)


def profile() -> dict[str, Any]:
    """The applicant's record; re-read when the file changes, {} when absent."""
    path = profile_path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return {}
    with _LOCK:
        if _CACHE["key"] == key:
            return _CACHE["data"]
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            # A half-written file keeps the last good record.
            return _CACHE["data"]
        _CACHE.update(key=key, data=data if isinstance(data, dict) else {})
        return _CACHE["data"]


def _group(name: str) -> dict[str, Any]:
    value = profile().get(name)
    return value if isinstance(value, dict) else {}


def personal(key: str, default: Any = "") -> Any:
    value = _group("personal").get(key)
    return default if value in (None, "") else value


def preference(key: str, default: Any = None) -> Any:
    value = _group("preferences").get(key)
    return default if value in (None, "") else value


def fact(key: str, default: Any = None) -> Any:
    """A recorded fact, wherever in the profile it was written."""
    for group in ("facts", "preferences", "personal"):
        value = _group(group).get(key)
        if value not in (None, ""):
            return value
    return default


def records(name: str) -> list[dict[str, Any]]:
    return [item for item in (profile().get(name) or []) if isinstance(item, dict)]


# --------------------------------------------------------------- countries


@dataclass(frozen=True)
class Country:
    """One country as forms spell it, in every language they are written in."""

    iso2: str = ""
    iso3: str = ""
    numeric: str = ""
    dial: str = ""
    name: str = ""          # its own spelling in lists ("Türkiye")
    english: str = ""       # what an English text box expects ("Turkey")
    native: str = ""
    demonym: str = ""       # "Turkish"
    currency: str = ""
    language: str = ""      # its main language, in English
    bloc: str = ""          # "EU" / "EFTA" / ""
    utc: float | None = None
    names: tuple[str, ...] = ()
    demonyms: tuple[str, ...] = ()
    language_names: tuple[str, ...] = ()
    shared_dial: bool = False

    def __bool__(self) -> bool:
        return bool(self.iso2)

    @property
    def key(self) -> str:
        """The key the pay table and the legal reader use ("turkiye")."""
        return _KEY_BY_ISO.get(self.iso2) or fold(self.english or self.name)

    @property
    def dial_code(self) -> str:
        return f"+{self.dial}" if self.dial else ""

    @property
    def dial_label(self) -> str:
        """"Türkiye (+90)" -- the way most lists write the row."""
        return f"{self.name} ({self.dial_code})" if self.dial else self.name

    @property
    def spellings(self) -> tuple[str, ...]:
        """The names worth typing into a search box, most likely first."""
        latin = [n.title() for n in self.names if n.isascii()]
        return tuple(dict.fromkeys(x for x in (self.english, self.name, self.native, *latin) if x))

    # ---- recognising it on a page
    @property
    def name_pattern(self) -> str:
        """Regex source matching any of its names; never matches when empty."""
        ordered = sorted(set(self.names), key=lambda n: (-len(n), n))
        body = "|".join(r"[\s\-&,.'()]+".join(re.escape(w) for w in n.split()) for n in ordered)
        return rf"(?<![a-z])(?:{body})(?![a-z])" if body else r"(?!)"

    @property
    def value_pattern(self) -> str:
        """What a row's VALUE says in any language: ISO, UN or dial code."""
        if not self:
            return r"(?!)"
        i2, i3 = self.iso2.lower(), self.iso3.lower()
        dial = "" if self.shared_dial or not self.dial else f"|{self.dial}"
        return rf"^\s*\+?\s*(?:{i2}|{i3}|{self.numeric}{dial})(?:[-_]{i2})?\s*$"

    @property
    def dial_pattern(self) -> str:
        """The digits of its dial code, or something that never matches."""
        return self.dial or r"(?!)"

    @property
    def word_pattern(self) -> str:
        """Its names and nationality words, folded: "is this row about it?"."""
        words = {*self.names, *(fold(d) for d in self.demonyms)}
        ordered = sorted((w for w in words if w), key=lambda n: (-len(n), n))
        body = "|".join(re.escape(w).replace(r"\ ", r"\s+") for w in ordered)
        return rf"(?<![a-z])(?:{body})(?![a-z])" if body else r"(?!)"

    def named_in(self, text: Any) -> bool:
        return bool(re.search(self.name_pattern, fold(text)))

    def mentioned_in(self, text: Any) -> bool:
        """The country or its nationality is written in ``text``."""
        return bool(re.search(self.word_pattern, fold(text)))

    def is_row(self, text: Any = "", value: Any = "") -> bool:
        """Is this list row the country? Its value speaks before its name."""
        if not self:
            return False
        shown = str(text or "")
        # THE BARE DIAL DIGITS CAN BE A SITE'S OWN ROW NUMBER: Avature numbers
        # its countries, 90 is Guernsey, and that was chosen (2026-12-25). A row
        # that names some other place is not home for carrying them.
        if value and re.match(self.value_pattern, str(value), re.I) and not (
            str(value).strip() == str(self.dial) and re.search(r"[^\W\d_]{3}", shown)
            and not self.named_in(shown)
        ):
            return True
        if self.dial and re.search(rf"\+\s*{self.dial}\b", shown):
            if not self.shared_dial or self.named_in(shown):
                return True
        return self.named_in(shown)


NOWHERE = Country()

#: The pay table's keys where they are not simply the English name.
_KEY_BY_ISO = {
    "TR": "turkiye", "US": "united states", "GB": "united kingdom", "CZ": "czechia",
    "AE": "united arab emirates", "BA": "bosnia and herzegovina", "MK": "north macedonia",
}


@functools.lru_cache(maxsize=1)
def countries() -> dict[str, Country]:
    raw = json.loads(COUNTRY_TABLE.read_text(encoding="utf-8"))
    dials: dict[str, int] = {}
    for row in raw.values():
        dials[row["dial"]] = dials.get(row["dial"], 0) + 1
    out = {}
    for iso2, row in raw.items():
        names = dict.fromkeys(fold(n) for n in (row.get("english"), row["name"], row["native"], *row["names"]) if n)
        out[iso2] = Country(
            iso2=iso2, iso3=row["iso3"], numeric=row["numeric"], dial=row["dial"], name=row["name"],
            english=row.get("english") or row["name"], native=row["native"], demonym=row["demonym"],
            currency=row["currency"], language=row["language"], bloc=row.get("bloc", ""), utc=row.get("utc"),
            names=tuple(names), demonyms=tuple(row.get("demonyms") or (row["demonym"],)),
            language_names=tuple(row["language_names"]), shared_dial=dials[row["dial"]] > 1,
        )
    return out


@functools.lru_cache(maxsize=2048)
def country(value: str) -> Country:
    """The country a name, ISO code or nationality word means, or NOWHERE."""
    raw = str(value or "").strip()
    if not raw:
        return NOWHERE
    table = countries()
    if len(raw) == 2 and raw.upper() in table:
        return table[raw.upper()]
    probe = fold(raw)
    for item in table.values():
        if probe in item.names or probe == item.key or (len(raw) == 3 and raw.upper() == item.iso3):
            return item
    for item in table.values():
        if any(probe == fold(d) for d in item.demonyms):
            return item
    return NOWHERE


def home() -> Country:
    """Where the applicant lives."""
    return country(str(personal("country_residence") or personal("country_citizenship")))


def citizenships() -> list[Country]:
    raw = personal("country_citizenship") or personal("country_residence")
    values = raw if isinstance(raw, list) else re.split(r"\s*[,;/|]\s*", str(raw or ""))
    return [c for c in (country(str(v)) for v in values) if c]


def citizenship() -> Country:
    held = citizenships()
    return held[0] if held else NOWHERE


def phone_country() -> Country:
    """The country of the phone number: its dial code decides, not the address."""
    digits = re.sub(r"\D", "", str(personal("phone_country_code") or ""))
    here = home()
    if not digits or digits == here.dial:
        return here
    for item in (*citizenships(), *countries().values()):
        if item.dial == digits:
            return item
    return here


def city() -> str:
    return str(personal("city")).strip()


def home_place() -> str:
    """"Istanbul, Turkey" -- the place an English form expects."""
    return ", ".join(p for p in (city(), home().english) if p)


# --------------------------------------------------------------- legal standing


def article(word: str) -> str:
    return "an" if re.match(r"(?i)[aeiou]", str(word or "")) else "a"


def citizen_phrase(verb: str = "living in") -> str:
    """"a Turkish citizen living in Istanbul"; shorter when less is recorded."""
    nation = citizenship().demonym
    where = city() or home().english
    said = f"{article(nation)} {nation} citizen" if nation else "a citizen of my home country"
    return f"{said} {verb} {where}" if where else said


def _bool(value: Any) -> bool | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    return fold(value) not in {"no", "false", "0", "none"}


def work_authorized_in(where: str | Country | None) -> bool | None:
    """May the applicant work there without a new permit? None when unknown.

    Home and own citizenship: yes. An EU/EEA/Swiss citizen: anywhere in that
    area. A country listed in ``facts.work_authorized_countries``: yes.
    """
    target = where if isinstance(where, Country) else country(str(where or ""))
    if not target:
        return None
    if target == home():
        said = _bool(fact("home_work_authorized", fact("turkiye_work_authorized" if target.iso2 == "TR" else "local_work_authorized")))
        return True if said is None else said
    held = citizenships()
    if target in held:
        return True
    listed = fact("work_authorized_countries") or []
    listed = listed if isinstance(listed, list) else re.split(r"\s*[,;|]\s*", str(listed))
    if any(country(str(item)) == target for item in listed):
        return True
    if target.bloc:
        if any(c.bloc for c in held):
            return True
        return bool(_bool(fact("eu_work_authorized")))
    return False


# --------------------------------------------------------------- education


_DEGREE_LEVELS = (
    (4, r"ph\.?\s?d|doctor|doktor|dr\."),
    (3, r"master|m\.?\s?sc|m\.?\s?eng|mba|\bm\.?a\b|magister|diplom[- ]ing|yuksek lisans"),
    (2, r"bachelor|b\.?\s?sc|b\.?\s?eng|\bb\.?[as]\b|bba|\blisans|licen[cs]|undergraduate|laurea|grado"),
    (1, r"associate|on ?lisans|\bhnd\b|foundation degree"),
)
_LEVEL_WORDS = {4: "doctorate", 3: "master's degree", 2: "bachelor's degree", 1: "associate degree"}


def degree_level(record: dict[str, Any] | None = None) -> int:
    """4 doctorate, 3 master, 2 bachelor, 1 associate, 0 none recorded."""
    texts = [str(record.get("degree") or "")] if record else (
        [str(e.get("degree") or "") for e in records("education")] + [str(fact("highest_education") or "")])
    best = 0
    for text in texts:
        for level, rx in _DEGREE_LEVELS:
            if re.search(rx, fold(text) + " | " + text.casefold()):
                best = max(best, level)
                break
    return best


def highest_education() -> dict[str, Any]:
    rows = records("education")
    return max(rows, key=degree_level) if rows else {}


def degree_words() -> str:
    """"bachelor's degree"; "" when no higher education is recorded."""
    return _LEVEL_WORDS.get(degree_level(), "")


def field_of_study() -> str:
    row = highest_education()
    return str(row.get("major") or row.get("field") or "").strip()


def graduation_year() -> int | None:
    match = re.search(r"\d{4}", str(highest_education().get("end_date") or ""))
    return int(match.group()) if match else None


def is_student() -> bool:
    """Studying now: said so, or an education record still running."""
    said = _bool(fact("currently_student"))
    if said is not None:
        return said
    year = date.today().year
    return any(bool(e.get("is_current")) or int((re.search(r"\d{4}", str(e.get("end_date") or "")) or ["0"])[0]) > year
               for e in records("education"))


def degree_line() -> str:
    """"B.Sc. Computer Engineering, Anadolu University (2025)"."""
    row = highest_education()
    head = " ".join(p for p in (str(row.get("degree") or "").strip(), field_of_study()) if p)
    school = str(row.get("school") or "").strip()
    year = graduation_year()
    return ", ".join(p for p in (head, school) if p) + (f" ({year})" if year and head else "")


# --------------------------------------------------------------- work


_COMPANY_FILLER = frozenset(
    "it and the software group holding company services solutions technologies technology tech systems gmbh ag as inc "
    "ltd llc limited plc sa srl spa bv nv ab oy sti san tic ve co corp corporation international global".split())


@dataclass(frozen=True)
class Employer:
    name: str
    key: str                      # the word a question would use for it
    record: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def employers() -> list[Employer]:
    """Past and present employers with the one word that identifies each."""
    out = []
    for row in records("work_experience"):
        name = str(row.get("company") or "").strip()
        words = [w for w in fold(name).split() if w not in _COMPANY_FILLER and len(w) > 1]
        if words:
            out.append(Employer(name=name, key=words[0], record=row))
    return out


def current_title() -> str:
    said = str(personal("current_position_title") or "").strip()
    if said:
        return said
    rows = records("work_experience")
    return str((rows[0] if rows else {}).get("job_title") or "").strip()


def total_years() -> float:
    try:
        return float(preference("total_years_experience", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def minimum_reported_years() -> float:
    """The applicant's own floor for "how many years" answers (0 = the record)."""
    try:
        return float(preference("minimum_reported_experience_years", 0) or 0)
    except (TypeError, ValueError):
        return 0.0


def field_words() -> str:
    """The applicant's line of work in words: "IT systems, networks and support"."""
    said = str(fact("professional_field") or "").strip()
    return said or current_title() or field_of_study()


def works_in_it() -> bool:
    """Is the applicant's own record an IT one? Decides which trades are foreign."""
    said = _bool(fact("works_in_it"))
    if said is not None:
        return said
    text = fold(" ".join([field_of_study(), current_title(), str(fact("professional_field") or ""),
                          *(str(r.get("job_title") or "") for r in records("work_experience"))]))
    return bool(re.search(
        r"\b(?:it|ict|computer|software|systems?|network|infrastructure|cloud|devops|sre|cyber|security|data|"
        r"developer|programmer|help ?desk|informati\w*|administrator|sysadmin|web|bilisim|bilgisayar)\b", text))


# --------------------------------------------------------------- languages


def native_languages() -> list[str]:
    """Languages recorded as native ("turkish_level": "Native"), in English."""
    out = []
    for key, value in _group("preferences").items():
        match = re.fullmatch(r"([a-z_]+?)_(?:level|cefr)", str(key))
        if match and re.search(r"native|mother|bilingual|muttersprach|ana dil", fold(value)):
            out.append(match.group(1).replace("_", " ").title())
    if not out:
        said = str(fact("native_language") or "").strip() or home().language
        out = [said] if said else []
    return list(dict.fromkeys(out))


def native_language() -> str:
    held = native_languages()
    return held[0] if held else ""


def language_spellings(name: str) -> tuple[str, ...]:
    """How forms in other languages write a language's name."""
    probe = fold(name)
    for item in countries().values():
        if fold(item.language) == probe:
            return tuple(dict.fromkeys((item.language, *item.language_names)))
    return (name,) if name else ()


def written_languages() -> list[str]:
    """The languages free text may be written in: native ones and fluent ones.

    ``preferences.answer_languages`` overrides it.
    """
    said = preference("answer_languages")
    if said:
        return [str(x).strip().title() for x in (said if isinstance(said, list) else re.split(r"[,;|]", str(said))) if str(x).strip()]
    out = ["English", *native_languages()]
    for key, value in _group("preferences").items():
        match = re.fullmatch(r"([a-z_]+?)_cefr", str(key))
        if match and re.match(r"(?i)\s*(?:b2|c1|c2)", str(value)):
            out.append(match.group(1).replace("_", " ").title())
    return list(dict.fromkeys(out))


# --------------------------------------------------------------- links, licence


def own_link_pattern() -> str:
    """Regex source of the pages that are really the applicant's."""
    parts = [r"(?:[a-z]{2,3}\.|www\.)?linkedin\.com"]
    for key in ("github_url", "website", "portfolio_url"):
        url = re.sub(r"(?i)^https?://(?:www\.)?", "", str(personal(key) or "")).strip("/ ")
        if url:
            parts.append(r"(?:www\.)?" + re.escape(url) + r"(?![\w-])")
    return "|".join(parts)


def licence_classes() -> tuple[str, ...]:
    raw = str(preference("driving_license_classes") or "")
    return tuple(dict.fromkeys(x.upper() for x in re.findall(r"[A-Za-z]{1,2}\d?E?", raw)))


def holds_licence() -> bool:
    return bool(_bool(preference("driving_license"))) or bool(licence_classes())


# --------------------------------------------------------------- phone


def national_number() -> str:
    """The subscriber digits of the recorded number: no dial code, no trunk 0."""
    return strip_dial(str(personal("phone") or ""), None)


def national_length() -> int:
    """How many digits the applicant's national number has (10 when unknown)."""
    return len(national_number()) or 10


def strip_dial(value: str, length: int | None = 0) -> str:
    """The national digits of a number written with or without its dial code.

    ``length`` is the national length that decides whether leading digits are
    the dial code; None reads the recorded number, whose own length is what is
    being measured.
    """
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    code = phone_country().dial
    if digits.startswith("00"):
        digits, raw = digits[2:], "+"
    if length is None:
        if code and raw.startswith("+") and digits.startswith(code):
            digits = digits[len(code):]
        elif code and digits.startswith(code) and len(digits) >= len(code) + 10:
            digits = digits[len(code):]
        return digits.lstrip("0")
    want = length or national_length()
    if code and digits.startswith(code) and len(digits) >= len(code) + want:
        return digits[len(code):]
    if digits.startswith("0") and len(digits) >= want + 1:
        return digits[1:]
    return digits


def own_email(value: Any, label: Any = "") -> str:
    """The applicant's address when ``value`` is an e-mail that is not theirs, else "".

    A model asked for the "El. paštas" of a Lithuanian form invented
    name@email.com, and the page agent misspelled the real one (2026-12-25).
    Another person's box ("Referee e-mail") is not corrected.
    """
    text, mine = str(value or "").strip(), str(personal("email") or "").strip()
    if not mine or text.casefold() == mine.casefold() or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", text):
        return ""
    if re.search(r"(?i)\b(?:refer\w*|supervisor|manager|employer|company|emergency|recruiter|contact person)\b", str(label or "")):
        return ""
    return mine


def full_phone() -> str:
    """"+905301234566", or "" when no number is recorded."""
    number = national_number()
    code = phone_country().dial or re.sub(r"\D", "", str(personal("phone_country_code") or ""))
    return f"+{code}{number}" if number and code else number


def dial() -> str:
    """The digits of the dial code ("90"), "" when unknown."""
    return phone_country().dial or re.sub(r"\D", "", str(personal("phone_country_code") or ""))


def dial_code() -> str:
    return f"+{dial()}" if dial() else ""


def dial_row() -> str:
    """"Turkey +90" -- the row asked for when a list has shown none yet."""
    return f"{phone_country().english} {dial_code()}".strip()


def is_international(digits: str) -> bool:
    """Do these digits hold the whole number, dial code included?"""
    code, only = dial(), re.sub(r"\D", "", str(digits or ""))
    return bool(code) and only.startswith(code) and len(only) == len(code) + national_length()


def starts_with_dial(value: str) -> bool:
    code, only = dial(), re.sub(r"\D", "", str(value or ""))
    return bool(code) and only.startswith(code)


# --------------------------------------------------------------- the person in text


def own_countries() -> list[Country]:
    """Residence, citizenships, phone country: each once."""
    out: list[Country] = []
    for item in (home(), *citizenships(), phone_country()):
        if item and item not in out:
            out.append(item)
    return out


def own_country_key(text: Any) -> str | None:
    """The key of the applicant's country ``text`` spells out in full, or None."""
    probe = fold(text)
    if not probe:
        return None
    for item in own_countries():
        if probe == item.key or probe in item.names:
            return item.key
    return None


def names_own_place(text: Any) -> bool:
    """Does the text name their country, nationality or city?"""
    said = fold(text)
    if any(item.mentioned_in(said) for item in own_countries()):
        return True
    town = fold(city())
    return bool(town and re.search(rf"\b{re.escape(town)}\b", said))


def country_search_stems(item: Country) -> tuple[str, ...]:
    """Distinct three-letter heads of a country's names: what a filter is given."""
    stems: list[str] = []
    for name in (item.english, item.name, item.native):
        head = str(name or "")[:3]
        if len(head) == 3 and head not in stems:
            stems.append(head)
    for name in [n for n in item.names if n.isascii() and " " not in n][:6]:
        head = name[:3].title()
        if head not in stems:
            stems.append(head)
    return tuple(stems[:4])


@dataclass(frozen=True)
class Language:
    name: str
    level: str = ""
    cefr: str = ""
    native: bool = False


def languages() -> list[Language]:
    """Every language on record, native first, then English, then as written."""
    prefs = _group("preferences")
    found: dict[str, dict[str, str]] = {}
    for key, value in prefs.items():
        match = re.fullmatch(r"([a-z_]+?)_(level|cefr|cefr_level)", str(key))
        if match and value not in (None, "") and fold(value) not in {"none", "no"}:
            found.setdefault(match.group(1).replace("_", " ").title(), {})[match.group(2).split("_")[0]] = str(value)
    native = set(native_languages())
    out = [Language(n, found.get(n, {}).get("level", "") or "Native", found.get(n, {}).get("cefr", "") or "C2", True)
           for n in native_languages()]
    rest = [Language(n, v.get("level", ""), v.get("cefr", "")) for n, v in found.items() if n not in native]
    rest.sort(key=lambda item: item.name != "English")
    return out + rest


def language_names() -> list[str]:
    return [item.name for item in languages()]


def place_with_country(place: str, item: Country | None = None) -> str:
    """"Istanbul, Turkey"."""
    where = item or home()
    return ", ".join(p for p in (str(place or "").strip(), where.english) if p)


def permit_need_sentence(place: str) -> str:
    """The one sentence on standing abroad every engine writes."""
    return (f"I would need a work permit to work in {place}. I am {citizen_phrase('based in')} "
            "and would require employer visa sponsorship; I am ready to relocate.")


def age() -> int | None:
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(personal("date_of_birth") or ""))
    if not match:
        return None
    born, today = date(*map(int, match.groups())), date.today()
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def is_adult() -> bool:
    return age() is None or age() >= 18


def held_language(name: str) -> Language | None:
    probe = fold(name)
    return next((item for item in languages() if fold(item.name) == probe), None)


def joined(words: list[str] | tuple[str, ...], last: str = "or") -> str:
    """"English, Turkish or German"."""
    items = [w for w in words if w]
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} {last} {items[-1]}" if items else ""


#: Countries that move their clocks in summer, besides the European ones.
_SUMMER_TIME = frozenset("GB US CA AU NZ UA MD IL EG LB CL PY BA RS ME MK AL".split())


def utc_offsets() -> tuple[float, float] | None:
    """The applicant's (standard, summer) offset from UTC, None when unknown.

    The larger countries span several zones, so ``utc_offset`` in the profile
    ("-8, -7") wins over the country table when it is set.
    """
    said = [float(x) for x in re.findall(r"[-+]?\d+(?:\.\d+)?", str(fact("utc_offset") or ""))][:2]
    if said:
        return said[0], said[-1]
    here = home()
    if here.utc is None:
        return None
    summer = (here.bloc and here.iso2 != "IS") or here.iso2 in _SUMMER_TIME
    return here.utc, here.utc + (1 if summer else 0)


def lives_in_emea() -> bool:
    zone = utc_offsets()
    return bool(zone) and 0 <= zone[0] <= 4 and bool(home())


def summary_line() -> str:
    """One factual sentence about the applicant's background, from the record."""
    said = str(fact("professional_summary") or "").strip()
    if said:
        return said
    years = _group("skills_years")
    ranked = sorted((k for k in years if str(years[k]).replace(".", "", 1).isdigit()), key=lambda k: -float(years[k]))[:7]
    skills = joined([str(k).replace("_", " ") for k in ranked], "and")
    title = current_title() or (f"{field_words()} professional" if field_words() else "Professional")
    return f"{title} with hands-on experience" + (f" in {skills}." if skills else ".")


def standing_abroad() -> bool:
    """Right to work in a country the form did not name (assumed foreign)."""
    return bool(_bool(fact("eu_work_authorized", fact("work_authorized_abroad"))))


def job_country(job: Any) -> Country:
    """The country a role is in: its own location, or NOWHERE."""
    from app.country_pay import resolve_country

    place = job.get("location") if isinstance(job, dict) else getattr(job, "location", "")
    return country(resolve_country(str(place or "")) or "")


def needs_sponsorship(where: str | Country | None = None) -> bool:
    """Would the applicant need a permit for a job there (abroad when unnamed)?"""
    said = work_authorized_in(where) if where else None
    if said is not None:
        return not said
    recorded = _bool(fact("requires_visa_sponsorship"))
    return True if recorded is None else recorded


# --------------------------------------------------------- role and place


#: ISO 639-1 codes the language detectors report.
_LANGUAGE_CODES = {
    "english": "en", "german": "de", "dutch": "nl", "flemish": "nl", "french": "fr", "spanish": "es", "italian": "it",
    "portuguese": "pt", "polish": "pl", "swedish": "sv", "danish": "da", "norwegian": "no", "finnish": "fi",
    "czech": "cs", "slovak": "sk", "hungarian": "hu", "romanian": "ro", "slovenian": "sl", "croatian": "hr",
    "serbian": "sr", "bulgarian": "bg", "greek": "el", "lithuanian": "lt", "latvian": "lv", "estonian": "et",
    "russian": "ru", "ukrainian": "uk", "turkish": "tr", "arabic": "ar", "hebrew": "he", "japanese": "ja",
    "korean": "ko", "mandarin": "zh", "chinese": "zh", "cantonese": "zh", "luxembourgish": "lb",
    "hindi": "hi", "urdu": "ur", "bengali": "bn", "tamil": "ta", "persian": "fa", "vietnamese": "vi",
    "indonesian": "id", "thai": "th",
}


def language_code(name: str) -> str:
    return _LANGUAGE_CODES.get(fold(name), "")


def working_languages() -> list[Language]:
    """Languages good enough to work in: native, or B2 and above."""
    return [item for item in languages() if item.native or item.cefr.upper() in {"B2", "C1", "C2"}
            or (not item.cefr and fold(item.level) in {"advanced", "fluent", "professional", "native"})]


def working_language_codes() -> frozenset[str]:
    """Adverts and forms in these languages are read; English always is."""
    return frozenset({"en", *(language_code(item.name) for item in working_languages())}) - {""}


def no_permit_needed_at(location: Any) -> bool:
    """May the applicant work at this written place without a new permit?"""
    # "Turkey and Azerbaijan": a posting that also covers their country does.
    if any(item.mentioned_in(fold(location)) for item in own_countries()):
        return True
    where = job_country({"location": location})
    if where:
        return work_authorized_in(where) is True
    return names_own_place(location)


def city_spellings() -> tuple[str, ...]:
    """The city as lists spell it: "Istanbul" / "İstanbul"."""
    own = city()
    native = str(personal("city_native") or "")
    if not native and home().iso2 == "TR" and own.startswith("I"):
        native = "İ" + own[1:]
    return tuple(dict.fromkeys(x for x in (own, native) if x))


def file_stem() -> str:
    """"Alex_Sample" -- the start of a document's file name."""
    parts = re.findall(r"[A-Za-z0-9]+", fold(str(personal("full_name") or "")))
    return "_".join(part.title() for part in parts) or "Applicant"


def start_phrase() -> str:
    """"can start immediately" / "can start after a notice period of 30 days"."""
    days = str(preference("notice_period_days", "") if preference("notice_period_days") is not None else "").strip()
    when = str(preference("start_availability") or "").strip()
    if days.isdigit() and int(days) > 0:
        return f"can start after a notice period of {int(days)} days"
    if when and not re.search(r"(?i)immediate|now|asap|sofort|hemen", when):
        return f"can start {when[0].lower() + when[1:]}"
    return "can start immediately"


def role_titles() -> tuple[str, ...]:
    """The job titles on record, newest first: what an unset search looks for."""
    titles = [str(row.get("job_title") or row.get("title") or "").strip() for row in records("work_experience")]
    return tuple(dict.fromkeys(t for t in titles if t and not re.search(r"(?i)\bintern\b|trainee|working student", t)))


def easy_profile() -> dict[str, Any]:
    """The flat facts the Easy Apply engine reads, taken from the profile.

    ``config.json`` used to repeat them by hand; a value set there (or in
    ``my_settings.json``) still wins.
    """
    def wants(key: str) -> bool:
        said = _bool(preference(key))
        return True if said is None else said

    english, german = held_language("English"), held_language("German")
    days = str(preference("notice_period_days") or 0)
    start = str(preference("start_availability") or "Immediately")
    return {
        "english_level": (english.level if english else "") or "None",
        "english_cefr_level": english.cefr if english else "None",
        "german_level": (german.level if german else "") or "None",
        "german_cefr_level": german.cefr if german else "None",
        "remote_work": wants("remote_work"), "hybrid_work": wants("hybrid_work"), "onsite_work": wants("onsite_work"),
        "willing_to_travel": wants("willing_to_travel"), "willing_to_relocate": wants("willing_to_relocate"),
        "relocation_availability": start,
        "notice_period_days": int(days) if days.isdigit() else 0,
        "notice_period_text": start,
        "driving_license": holds_licence(),
        "eu_work_authorization": standing_abroad() or any(c.bloc for c in citizenships()),
        "eu_sponsorship_required": not (standing_abroad() or any(c.bloc for c in citizenships())),
    }


def knowledge_path() -> Path:
    """The career records: ``APPLICANT_KNOWLEDGE``, or beside the profile."""
    said = os.environ.get("APPLICANT_KNOWLEDGE")
    return Path(said) if said else ROOT / "app" / "external" / "career_knowledge.json"


def knowledge() -> dict[str, Any]:
    """What the applicant has done, record by record; {} when none is written."""
    try:
        data = json.loads(knowledge_path().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
