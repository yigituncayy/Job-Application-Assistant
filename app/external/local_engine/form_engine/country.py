"""Every country question on every kind of control, answered in one place.

WHY THIS FILE EXISTS.

"Which country?" is asked more often than any other question on an application
form, in more shapes than any other question, and it was answered in six
different places: a canonical-alias table in ``utils``, a dial-code branch in
``choice_writing``, a typing ladder in ``autocomplete``, a "not listed -> Other"
fallback, an intent in ``ai/``, and a profile lookup in ``answers``. Each knew
part of the problem. The failures were always the seam between them:

* SuccessFactors draws a NATIVE ``<select>`` holding every country. The engine
  classified it as a search box, typed "Turkey", then "Türkiye", ran the search
  with Enter, got three unrelated rows, gave up -- and chose **"Asia/Pacific
  Other"** from a list that contained Turkey the whole time. Reading the
  options was never attempted; they were all sitting in ``select.options``.
* Greenhouse draws it as react-select over 244 rows whose value never leaves
  JavaScript, and only narrows when something is typed.
* SmartRecruiters draws it as a web component inside a shadow root.
* Phone widgets draw it as a flag button whose row reads "🇹🇷 (+90) Türkiye"
  and whose filter matches the DIGITS, not the name.
* Some forms want the name, some the ISO code, some the dial code, and some
  the nationality ("Turkish").

WHAT IT DECIDES, IN ORDER.

1.  WHICH country the question is about -- residence, citizenship, the phone's
    dial code, the address, the job's location.
2.  WHAT FORM the control wants it in -- name, dial code, ISO-2/3, nationality.
3.  WHICH OPTION says that, out of the ones this control actually offers,
    scored rather than string-matched: an option is the country if what it says
    IS the country once flags, dial codes, brackets and "Republic of" are taken
    off it.
4.  HOW to commit it on this particular control -- a native select is selected,
    a listbox is clicked, a typeahead is typed into and then clicked, a text
    box is typed into.

AND THE ONE RULE THAT MATTERS MOST: "Other" / "Not listed" is chosen only after
the control's OWN COMPLETE OPTION LIST has been read and proven not to contain
the country. A bucket like "Asia/Pacific Other" is never a match for a country
that is in the list; picking one is a claim about the applicant, and it was
being made on the evidence of a failed search.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field as dataclass_field
from typing import Iterable

from .... import obs

# --------------------------------------------------------------------------- #
# What a question can be asking for
# --------------------------------------------------------------------------- #

#: The name, in whatever spelling the control offers ("Turkey", "Türkiye").
WANT_NAME = "name"
#: The international dialling code, as a phone widget lists it ("+90").
WANT_DIAL = "dial"
#: The two- or three-letter code, as some government-style forms list it.
WANT_ISO = "iso"
#: The adjective ("Turkish"), which nationality questions sometimes list.
WANT_NATIONALITY = "nationality"


@dataclass(frozen=True)
class Country:
    """One country, in every form an application form has asked for it."""

    key: str
    name: str
    iso2: str
    iso3: str
    dial: str
    nationality: str
    aliases: tuple[str, ...] = dataclass_field(default_factory=tuple)

    @property
    def all_names(self) -> tuple[str, ...]:
        return (self.name, *self.aliases)


def _c(key, name, iso2, iso3, dial, nationality, *aliases) -> Country:
    return Country(key, name, iso2, iso3, dial, nationality, tuple(aliases))


#: THE COUNTRIES THIS APPLICANT MEETS.
#:
#: Not a world atlas: the applicant's own country, everywhere he applies, and
#: the places whose forms he fills. Each row carries the English name, the
#: endonym, the codes, the dial code, the demonym and the spellings the ATS
#: locales of those places actually print. Aliases are matched folded, so case,
#: accents and the Turkish dotless i cost nothing here.
COUNTRIES: tuple[Country, ...] = (
    _c("turkiye", "Türkiye", "TR", "TUR", "90", "Turkish",
       "Turkey", "Turkiye", "Republic of Türkiye", "Republic of Turkey",
       "Türkiye Cumhuriyeti", "Turkiye Cumhuriyeti",
       "Türkei", "Turkei", "Turquie", "Turchia", "Turquía", "Turquia",
       "Turkije", "Turcja", "Turecko", "Turkiet", "Tyrkiet", "Turkki",
       "Türgi", "Turgi", "Turcija", "Turkija", "Türkiye/Turkey",
       "Turkey (Türkiye)", "Türkiye (Turkey)", "Turkiye (Turkey)"),
    _c("germany", "Germany", "DE", "DEU", "49", "German",
       "Deutschland", "Allemagne", "Alemania", "Germania", "Duitsland",
       "Niemcy", "Tyskland", "Saksa", "Almanya", "Federal Republic of Germany"),
    _c("netherlands", "Netherlands", "NL", "NLD", "31", "Dutch",
       "The Netherlands", "Nederland", "Pays-Bas", "Niederlande",
       "Países Bajos", "Paesi Bassi", "Holland", "Hollanda", "Holandia"),
    _c("belgium", "Belgium", "BE", "BEL", "32", "Belgian",
       "België", "Belgie", "Belgique", "Belgien", "Bélgica", "Belçika"),
    _c("austria", "Austria", "AT", "AUT", "43", "Austrian",
       "Österreich", "Osterreich", "Autriche", "Avusturya"),
    _c("switzerland", "Switzerland", "CH", "CHE", "41", "Swiss",
       "Schweiz", "Suisse", "Svizzera", "Suiza", "İsviçre", "Isvicre"),
    _c("france", "France", "FR", "FRA", "33", "French",
       "Frankreich", "Francia", "Frankrijk", "Fransa", "Francja"),
    _c("spain", "Spain", "ES", "ESP", "34", "Spanish",
       "España", "Espana", "Espagne", "Spanien", "Spagna", "İspanya", "Ispanya"),
    _c("portugal", "Portugal", "PT", "PRT", "351", "Portuguese",
       "Portekiz", "Portugalia"),
    _c("italy", "Italy", "IT", "ITA", "39", "Italian",
       "Italia", "Italie", "Italien", "İtalya", "Italya"),
    _c("ireland", "Ireland", "IE", "IRL", "353", "Irish",
       "Éire", "Eire", "Republic of Ireland", "İrlanda", "Irlanda", "Irlande"),
    _c("united_kingdom", "United Kingdom", "GB", "GBR", "44", "British",
       "UK", "U.K.", "Great Britain", "England", "Birleşik Krallık",
       "Birlesik Krallik", "Royaume-Uni", "Vereinigtes Königreich",
       "Reino Unido", "Regno Unito", "United Kingdom of Great Britain and Northern Ireland"),
    _c("sweden", "Sweden", "SE", "SWE", "46", "Swedish",
       "Sverige", "Schweden", "Suède", "Suecia", "İsveç", "Isvec"),
    _c("norway", "Norway", "NO", "NOR", "47", "Norwegian",
       "Norge", "Noreg", "Norwegen", "Norvège", "Noruega", "Norveç", "Norvec"),
    _c("denmark", "Denmark", "DK", "DNK", "45", "Danish",
       "Danmark", "Dänemark", "Danemark", "Dinamarca", "Danimarka"),
    _c("finland", "Finland", "FI", "FIN", "358", "Finnish",
       "Suomi", "Finnland", "Finlande", "Finlandia", "Finlandiya"),
    _c("iceland", "Iceland", "IS", "ISL", "354", "Icelandic",
       "Ísland", "Island", "İzlanda", "Izlanda"),
    _c("poland", "Poland", "PL", "POL", "48", "Polish",
       "Polska", "Polen", "Pologne", "Polonia", "Polonya"),
    _c("czechia", "Czechia", "CZ", "CZE", "420", "Czech",
       "Czech Republic", "Česko", "Cesko", "Česká republika",
       "Tschechien", "Chequia", "Çekya", "Cekya", "Çek Cumhuriyeti"),
    _c("slovakia", "Slovakia", "SK", "SVK", "421", "Slovak",
       "Slovensko", "Slowakei", "Slovaquie", "Eslovaquia", "Slovakya"),
    _c("hungary", "Hungary", "HU", "HUN", "36", "Hungarian",
       "Magyarország", "Magyarorszag", "Ungarn", "Hongrie", "Hungría", "Macaristan"),
    _c("romania", "Romania", "RO", "ROU", "40", "Romanian",
       "România", "Rumänien", "Roumanie", "Rumania", "Romanya"),
    _c("bulgaria", "Bulgaria", "BG", "BGR", "359", "Bulgarian",
       "България", "Bulgarien", "Bulgarie", "Bulgaristan"),
    _c("greece", "Greece", "GR", "GRC", "30", "Greek",
       "Ελλάδα", "Hellas", "Griechenland", "Grèce", "Grecia", "Yunanistan"),
    _c("croatia", "Croatia", "HR", "HRV", "385", "Croatian",
       "Hrvatska", "Kroatien", "Croatie", "Hırvatistan", "Hirvatistan"),
    _c("slovenia", "Slovenia", "SI", "SVN", "386", "Slovenian",
       "Slovenija", "Slowenien", "Slovénie", "Eslovenia", "Slovenya"),
    _c("estonia", "Estonia", "EE", "EST", "372", "Estonian",
       "Eesti", "Estland", "Estonie", "Estonya"),
    _c("latvia", "Latvia", "LV", "LVA", "371", "Latvian",
       "Latvija", "Lettland", "Lettonie", "Letonia", "Letonya"),
    _c("lithuania", "Lithuania", "LT", "LTU", "370", "Lithuanian",
       "Lietuva", "Litauen", "Lituanie", "Lituania", "Litvanya"),
    _c("luxembourg", "Luxembourg", "LU", "LUX", "352", "Luxembourgish",
       "Luxemburg", "Lussemburgo", "Lüksemburg", "Luksemburg"),
    _c("malta", "Malta", "MT", "MLT", "356", "Maltese"),
    _c("cyprus", "Cyprus", "CY", "CYP", "357", "Cypriot",
       "Kýpros", "Zypern", "Chypre", "Chipre", "Kıbrıs", "Kibris"),
    _c("united_states", "United States", "US", "USA", "1", "American",
       "United States of America", "USA", "U.S.", "U.S.A.", "America",
       "Vereinigte Staaten", "États-Unis", "Etats-Unis", "Estados Unidos",
       "Stati Uniti", "Amerika Birleşik Devletleri", "ABD"),
    _c("canada", "Canada", "CA", "CAN", "1", "Canadian",
       "Kanada", "Canadá"),
    _c("australia", "Australia", "AU", "AUS", "61", "Australian",
       "Australien", "Australie", "Avustralya"),
    _c("new_zealand", "New Zealand", "NZ", "NZL", "64", "New Zealander",
       "Neuseeland", "Nouvelle-Zélande", "Nueva Zelanda", "Yeni Zelanda"),
    _c("united_arab_emirates", "United Arab Emirates", "AE", "ARE", "971", "Emirati",
       "UAE", "U.A.E.", "Vereinigte Arabische Emirate",
       "Émirats arabes unis", "Birleşik Arap Emirlikleri"),
    _c("saudi_arabia", "Saudi Arabia", "SA", "SAU", "966", "Saudi",
       "Kingdom of Saudi Arabia", "KSA", "Saudi-Arabien", "Arabie saoudite",
       "Arabia Saudita", "Suudi Arabistan"),
    _c("qatar", "Qatar", "QA", "QAT", "974", "Qatari", "Katar"),
    _c("kuwait", "Kuwait", "KW", "KWT", "965", "Kuwaiti", "Kuveyt"),
    _c("bahrain", "Bahrain", "BH", "BHR", "973", "Bahraini", "Bahreyn"),
    _c("oman", "Oman", "OM", "OMN", "968", "Omani", "Umman"),
    _c("israel", "Israel", "IL", "ISR", "972", "Israeli", "İsrail", "Isral"),
    _c("india", "India", "IN", "IND", "91", "Indian",
       "Bharat", "Indien", "Inde", "Hindistan"),
    _c("singapore", "Singapore", "SG", "SGP", "65", "Singaporean",
       "Singapur", "Singapour", "Singapur"),
    _c("japan", "Japan", "JP", "JPN", "81", "Japanese",
       "Nippon", "Japon", "Japón", "Giappone", "Japonya"),
    _c("south_korea", "South Korea", "KR", "KOR", "82", "South Korean",
       "Korea, Republic of", "Republic of Korea", "Südkorea", "Corée du Sud",
       "Güney Kore", "Guney Kore"),
    _c("china", "China", "CN", "CHN", "86", "Chinese",
       "People's Republic of China", "Çin", "Cin", "Chine"),
    _c("brazil", "Brazil", "BR", "BRA", "55", "Brazilian",
       "Brasil", "Brasilien", "Brésil", "Brezilya"),
    _c("mexico", "Mexico", "MX", "MEX", "52", "Mexican",
       "México", "Mexiko", "Mexique", "Meksika"),
    _c("south_africa", "South Africa", "ZA", "ZAF", "27", "South African",
       "Südafrika", "Afrique du Sud", "Sudáfrica", "Güney Afrika"),
    _c("ukraine", "Ukraine", "UA", "UKR", "380", "Ukrainian",
       "Україна", "Ucrania", "Ucraina", "Oekraïne", "Ukrayna"),
    _c("russia", "Russia", "RU", "RUS", "7", "Russian",
       "Russian Federation", "Россия", "Russland", "Russie", "Rusia", "Rusya"),
    _c("azerbaijan", "Azerbaijan", "AZ", "AZE", "994", "Azerbaijani",
       "Azərbaycan", "Aserbaidschan", "Azerbaycan"),
    _c("georgia_country", "Georgia", "GE", "GEO", "995", "Georgian",
       "Sakartvelo", "Georgien", "Géorgie", "Gürcistan", "Gurcistan"),
)

# --------------------------------------------------------------------------- #
# Reading a country out of arbitrary text
# --------------------------------------------------------------------------- #

#: What a picker paints ONTO a country row and what it is still not: a flag,
#: a dial code, brackets, a separator, a leading region bucket.
_DECORATION = re.compile(r"[+()\[\]{}/|,–—-]+|\b\d{1,4}\b")
_FLAGS = re.compile("[\U0001F1E6-\U0001F1FF]+")
_PREFIXES = re.compile(
    r"^(?:the\s+|republic\s+of\s+|kingdom\s+of\s+|state\s+of\s+|"
    r"federal\s+republic\s+of\s+|people'?s\s+republic\s+of\s+)",
    re.I,
)

#: A bucket is not a country. These are the strings ATSs offer INSTEAD of a
#: country, and choosing one says "my country is not on your list".
_NOT_LISTED = re.compile(
    r"^\s*(?:"
    r"other|others|other\s*\(.*\)|not\s+listed|none\s+of\s+the\s+above|"
    r"prefer\s+not\s+to\s+say|n/?a|"
    r"(?:asia|africa|europe|america|middle\s*east|pacific|caribbean|oceania|latin\s*america)"
    r"[\s/&,-]*(?:pacific|europe|america)?[\s/&,-]*other|"
    r"rest\s+of\s+(?:the\s+)?world|diger|diğer|sonstige|autre|otro|altro"
    r")\s*$",
    re.I,
)


def fold(value: str) -> str:
    """Case, accent and Turkish-i insensitive form of ``value``.

    Deliberately its own function rather than the shared ``normalize_text``:
    that one is duplicated three ways across the engines and a country match
    must not change meaning when one of those copies is edited.
    """
    text = str(value or "")
    text = text.replace("ı", "i").replace("İ", "i").replace("I", "i")
    text = text.replace("ø", "o").replace("Ø", "o").replace("ß", "ss")
    text = text.replace("æ", "ae").replace("œ", "oe").replace("ł", "l")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text).strip().casefold()


def undecorate(value: str) -> str:
    """The country name inside a decorated row, or the row unchanged.

    ``"🇹🇷 (+90) Türkiye"`` and ``"Türkiye (Turkey)"`` and ``"Turkey +90"`` all
    name the same country; the decoration around the name is what differs
    between one picker and the next.
    """
    text = _FLAGS.sub(" ", str(value or ""))
    text = _DECORATION.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return _PREFIXES.sub("", text).strip()


_BY_FOLDED: dict[str, Country] = {}
_BY_ISO: dict[str, Country] = {}
_BY_DIAL: dict[str, list[Country]] = {}
#: Demonyms are kept apart from names on purpose: a list of demonyms is a
#: DIFFERENT question shape, and folding them into one index made a Nationality
#: list look like a country list.
_BY_NATIONALITY: dict[str, Country] = {}
for _country in COUNTRIES:
    for _name in _country.all_names:
        _BY_FOLDED.setdefault(fold(_name), _country)
        _BY_FOLDED.setdefault(fold(undecorate(_name)), _country)
    _BY_NATIONALITY[fold(_country.nationality)] = _country
    _BY_ISO[_country.iso2.casefold()] = _country
    _BY_ISO[_country.iso3.casefold()] = _country
    _BY_DIAL.setdefault(_country.dial, []).append(_country)


def find_country(value: str) -> Country | None:
    """The country ``value`` names, in any spelling, code or decoration.

    A sentence that merely MENTIONS a country is not that country: only the
    whole string, or the whole string once decoration is removed, counts. This
    is what stops "I am not a citizen of Turkey" from reading as Türkiye.
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    folded = fold(raw)
    hit = _BY_FOLDED.get(folded)
    if hit is not None:
        return hit
    bare = fold(undecorate(raw))
    if bare and bare != folded:
        hit = _BY_FOLDED.get(bare)
        if hit is not None:
            return hit
    # A CODE IS ONLY A CODE WHEN IT IS ALONE.
    #
    # "TR" is Türkiye; the "tr" inside a sentence is not. Two and three letter
    # lookups therefore require the whole string to be that code.
    if len(bare) in (2, 3) and bare.isalpha():
        return _BY_ISO.get(bare)
    return _BY_NATIONALITY.get(folded) or _BY_NATIONALITY.get(bare)


def dial_country(value: str) -> Country | None:
    """The country a dial code names ("+90", "0090", "90")."""
    digits = re.sub(r"\D+", "", str(value or ""))
    digits = re.sub(r"^00", "", digits)
    if not digits:
        return None
    for length in (4, 3, 2, 1):
        found = _BY_DIAL.get(digits[:length])
        if found and digits == digits[:length]:
            return found[0]
    return None


def is_not_listed_option(option: str) -> bool:
    """Is this row the list's way of saying "your country is not here"?"""
    return bool(_NOT_LISTED.match(str(option or "").strip()))


# --------------------------------------------------------------------------- #
# Choosing the row
# --------------------------------------------------------------------------- #

def option_score(country: Country, option: str, *, want: str = WANT_NAME) -> int:
    """How well one offered row answers "which country", 0 = not at all.

    Scored rather than matched, because the same list can offer "Türkiye",
    "Turkey (Türkiye)" and "Turkey +90" and any of them is right -- but a row
    that merely CONTAINS the name ("Turkey, excluding Northern Cyprus") must
    lose to one that IS the name.
    """
    raw = str(option or "").strip()
    if not raw or is_not_listed_option(raw):
        return 0
    folded = fold(raw)
    bare = fold(undecorate(raw))
    names = {fold(name) for name in country.all_names}
    names |= {fold(undecorate(name)) for name in country.all_names}
    names.discard("")

    if folded in names:
        return 100
    if bare in names:
        return 92
    if want == WANT_DIAL:
        # A DIAL LIST IS MATCHED BY ITS DIGITS.
        #
        # "Türkiye (+90)" and "+90" and "TR +90" are the same row to a phone
        # widget, and its filter narrows on the number, not the name.
        digits = re.sub(r"\D+", "", raw)
        if digits and digits.lstrip("0") == country.dial:
            return 88
    if want == WANT_ISO and folded in {country.iso2.casefold(), country.iso3.casefold()}:
        return 86
    if folded == fold(country.nationality) or bare == fold(country.nationality):
        return 80 if want == WANT_NATIONALITY else 60
    # A row that opens with the country and then qualifies it.
    for name in sorted(names, key=len, reverse=True):
        if len(name) >= 4 and (bare.startswith(name + " ") or bare.endswith(" " + name)):
            return 55
    return 0


def pick_option(
    country: Country,
    options: Iterable[str],
    *,
    want: str = WANT_NAME,
) -> str | None:
    """The row to commit, or None when this list does not offer the country."""
    best: tuple[int, str] | None = None
    for option in options:
        score = option_score(country, option, want=want)
        if score <= 0:
            continue
        if best is None or score > best[0] or (score == best[0] and len(option) < len(best[1])):
            best = (score, str(option))
    return best[1] if best else None


def not_listed_option(options: Iterable[str]) -> str | None:
    """The row that means "not on your list", when the list offers one."""
    for option in options:
        if is_not_listed_option(option):
            return str(option)
    return None


def search_terms(country: Country, *, want: str = WANT_NAME) -> list[str]:
    """What to TYPE into a search box, most likely to narrow the list first.

    A dial filter matches digits: typing "Türkiye (+90)" into one returns
    nothing, which is how a picker holding the right row was reported empty.
    """
    terms: list[str] = []

    def add(value: str) -> None:
        text = str(value or "").strip()
        if text and text not in terms:
            terms.append(text)

    if want == WANT_DIAL:
        add("+" + country.dial)
        add(country.dial)
    add(country.name)
    for alias in country.aliases[:4]:
        add(alias)
    add(country.iso2)
    return terms


# --------------------------------------------------------------------------- #
# Which country the question is about, and in what form
# --------------------------------------------------------------------------- #

#: Words that make a control a country question at all.
_COUNTRY_WORDS = re.compile(
    r"\b(country|countries|nationality|nationalities|citizenship|citizen|"
    r"pa(?:y|ï)s|land(?:es)?|nazione|paese|pa[ií]s|kraj|ülke|ulke|uyruk|"
    r"vatanda|tabiiyet|staatsangeh|staatsburg|nationalit)",
    re.I,
)

#: ...and the ones that say WHICH country fact is wanted.
_CITIZENSHIP = re.compile(
    r"\b(citizen|citizenship|nationality|nationalit|passport|uyruk|vatanda|"
    r"tabiiyet|staatsangeh|staatsb(?:u|ü)rger)", re.I,
)
_RESIDENCE = re.compile(
    r"\b(reside|residence|residency|living|live|home|address|domicile|"
    r"based|located|location|mailing|postal|ikamet|adres)", re.I,
)
_DIAL_WORDS = re.compile(
    r"\b(dial|calling|country\s*code|phone\s*code|area\s*code|prefix|"
    r"telefon\s*kodu|alan\s*kodu)", re.I,
)


def country_question(label: str, context: str = "", options: Iterable[str] = ()) -> str:
    """What this control wants, or "" when it is not a country question.

    The control's SHAPE is consulted before its words: a list whose rows carry
    dial codes is a phone picker even when its only label is "Country", which
    is exactly how Greenhouse labels it.
    """
    text = f"{label or ''} {context or ''}"
    rows = [str(option) for option in options if str(option).strip()]
    if rows:
        dialish = sum(1 for row in rows[:40] if re.search(r"\+\s*\d{1,4}", row))
        if dialish >= 3:
            return WANT_DIAL
    if _DIAL_WORDS.search(text):
        return WANT_DIAL
    if not _COUNTRY_WORDS.search(text):
        return ""
    if rows:
        named = sum(
            1 for row in rows[:60]
            if fold(row) in _BY_FOLDED or fold(undecorate(row)) in _BY_FOLDED
        )
        codes = sum(
            1 for row in rows[:60]
            if len(fold(row)) in (2, 3) and fold(row) in _BY_ISO
        )
        if codes >= 3 and codes >= named:
            return WANT_ISO
        nationalities = sum(1 for row in rows[:60] if fold(row) in _BY_NATIONALITY)
        if nationalities >= 3 and nationalities > named:
            return WANT_NATIONALITY
    if _CITIZENSHIP.search(text) or _RESIDENCE.search(text):
        return WANT_NAME
    return WANT_NAME


def wanted_value(country: Country, want: str) -> str:
    """The string to type when the control is a free-text box."""
    if want == WANT_DIAL:
        return "+" + country.dial
    if want == WANT_ISO:
        return country.iso2
    if want == WANT_NATIONALITY:
        return country.nationality
    return country.name


# --------------------------------------------------------------------------- #
# Committing it on the live control
# --------------------------------------------------------------------------- #

#: Read a control's own shape and, if it has one, its COMPLETE option list.
#: A native <select> carries every row in the DOM; nothing needs to be typed
#: or opened to read them, and not reading them is what chose "Asia/Pacific
#: Other" from a list containing Turkey.
_CONTROL_SHAPE = r"""
    (el) => {
      const NS = window.__EAA;
      const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
      const tag = String(el.tagName || '').toLowerCase();
      const role = String(el.getAttribute?.('role') || '').toLowerCase();
      const type = String(el.getAttribute?.('type') || '').toLowerCase();
      if (tag === 'select') {
        return {
          shape: 'select',
          options: [...el.options].map(o => clean(o.text || o.label || o.value)),
          value: clean(el.options[el.selectedIndex]?.text || ''),
        };
      }
      const expanded = el.getAttribute?.('aria-expanded');
      const owns = el.getAttribute?.('aria-controls') || el.getAttribute?.('aria-owns') || '';
      const shape = (role === 'combobox' || expanded !== null
                     || el.getAttribute?.('aria-haspopup') || owns)
        ? 'listbox'
        : (tag === 'input' || tag === 'textarea') ? 'text' : 'button';
      // What the control DISPLAYS, with any open menu taken off: react-select
      // paints the list inside the same box as the answer.
      const MENU = '[role="listbox"],[role="menu"],[class*="menu" i],'
        + '[id*="listbox" i],[class*="option" i]';
      const own = node => {
        let out = '';
        for (const child of node.childNodes || []) {
          if (child.nodeType === 3) { out += ' ' + child.nodeValue; continue; }
          if (child.nodeType !== 1) continue;
          if (child.matches && child.matches(MENU)) continue;
          out += ' ' + own(child);
        }
        return out;
      };
      let shown = clean(el.value || '');
      if (!shown) {
        let node = el;
        for (let depth = 0; node && depth < 4; depth++) {
          const text = clean(own(node));
          if (text && text.length <= 80) { shown = text; break; }
          if (text.length > 80) break;
          const root = node.getRootNode?.();
          node = node.parentElement || ((root && root.nodeType === 11) ? root.host : null);
        }
      }
      return {shape, options: [], value: shown, type, expanded: expanded === 'true'};
    }
"""


class CountryAnswerMixin:
    """The engine's single entry point for any country question."""

    def country_want(self, field) -> str:
        """"" unless this field is a country question; else what it wants."""
        return country_question(
            str(getattr(field, "label", "") or ""),
            str(getattr(field, "context_text", "") or "")[:400],
            list(getattr(field, "options", None) or []),
        )

    def country_for_field(self, field, want: str) -> Country | None:
        """Which country this particular question is about.

        Residence and citizenship are the same country for this applicant, so
        the distinction costs nothing today -- but it is read from the label
        rather than assumed, because the day they differ, guessing would put a
        claim about his status on a form.
        """
        personal: dict = {}
        try:
            personal = dict(getattr(self.answer_engine.profile, "personal", {}) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "country_for_field")
        text = f"{getattr(field, 'label', '')} {str(getattr(field, 'context_text', ''))[:200]}"
        if want == WANT_DIAL:
            source = personal.get("phone_country_code") or personal.get("country_residence")
            return dial_country(str(source or "")) or find_country(str(source or ""))
        if _CITIZENSHIP.search(text):
            source = personal.get("country_citizenship") or personal.get("country_residence")
        else:
            source = (
                personal.get("country_residence")
                or personal.get("country")
                or personal.get("country_citizenship")
            )
        return find_country(str(source or ""))

    def country_answer_text(self, field) -> str | None:
        """The value a free-text or model-facing path should use."""
        want = self.country_want(field)
        if not want:
            return None
        country = self.country_for_field(field, want)
        if country is None:
            return None
        return wanted_value(country, want)

    # ------------------------------------------------------------------ #

    def _country_control_shape(self, target) -> dict:
        try:
            from ..probe import eval_deep

            return dict(eval_deep(target, _CONTROL_SHAPE, default={}) or {})
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_control_shape")
            return {}

    def _country_committed(self, target, country: Country, want: str) -> bool:
        """Does the control now DISPLAY the country that was asked for?"""
        shape = self._country_control_shape(target)
        shown = str(shape.get("value") or "")
        if not shown:
            return False
        if want == WANT_DIAL:
            digits = re.sub(r"\D+", "", shown)
            if digits and digits.lstrip("0").startswith(country.dial):
                return True
        return option_score(country, shown, want=want) >= 55

    def answer_country_field(self, target, field, *, answer: str = "") -> bool:
        """Answer a country question on this control. True when committed.

        Returns False for anything that is not a country question, so the
        caller can fall through to its ordinary handling untouched.
        """
        want = self.country_want(field)
        if not want:
            return False
        country = self.country_for_field(field, want)
        if country is None and answer:
            country = find_country(answer) or dial_country(answer)
        if country is None:
            return False

        shape = self._country_control_shape(target)
        kind = str(shape.get("shape") or "")
        if self._country_committed(target, country, want):
            print(f"      ✓ {field.label[:60]}: zaten {country.name}")
            self._record_successful_operation(field, wanted_value(country, want))
            return True

        # 1. A NATIVE SELECT CARRIES ITS WHOLE LIST. Read it; never type at it.
        if kind == "select":
            options = [str(item) for item in (shape.get("options") or []) if str(item).strip()]
            choice = pick_option(country, options, want=want)
            if choice is None:
                return self._country_not_listed(target, field, country, options, want)
            if self._country_select_native(target, choice):
                return self._country_accept(field, country, want, choice, "select")
            return False

        # 2. A LISTBOX / TYPEAHEAD. Read what it offers, click the row, and
        #    only type when the row is not there to be clicked.
        if kind in ("listbox", "button"):
            options = self._country_live_options(target, field)
            choice = pick_option(country, options, want=want) if options else None
            if choice is not None and self._country_click_option(target, choice):
                if self._country_committed(target, country, want):
                    return self._country_accept(field, country, want, choice, "listbox")
            if self._country_type_and_pick(target, field, country, want):
                return True
            if options and pick_option(country, options, want=want) is None:
                return self._country_not_listed(target, field, country, options, want)
            return False

        # 3. A PLAIN TEXT BOX. The name is the answer.
        if kind == "text":
            value = wanted_value(country, want)
            try:
                target.fill(value, timeout=6_000)
                self.page.wait_for_timeout(120)
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "answer_country_field.text")
                return False
            return self._country_accept(field, country, want, value, "text")
        return False

    # ------------------------------------------------------------------ #

    def _country_accept(self, field, country: Country, want: str, choice: str, how: str) -> bool:
        print(f"      ✓ {field.label[:60]}: {choice} [{how}]")
        obs.event(
            "country.answered",
            label=str(getattr(field, "label", ""))[:80],
            country=country.key, want=want, choice=choice[:60], how=how,
        )
        try:
            self._record_successful_operation(field, choice)
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_accept")
        return True

    def _country_not_listed(self, target, field, country, options, want) -> bool:
        """Only now may a bucket be chosen -- the list has been read.

        The whole list was in hand and the country was not in it. That, and
        nothing weaker, is what "Other" is allowed to mean.
        """
        fallback = not_listed_option(options)
        obs.event(
            "country.not_listed",
            label=str(getattr(field, "label", ""))[:80],
            country=country.key, options=len(list(options)),
            fallback=str(fallback or "")[:40],
        )
        if fallback is None:
            print(
                f"      ! {field.label[:60]}: {country.name} listede yok ve "
                f"'Other' satırı da yok ({len(list(options))} satır okundu)"
            )
            return False
        print(
            f"      [COUNTRY] {country.name} bu listede yok ({len(list(options))} "
            f"satır okundu) -> {fallback}"
        )
        if self._country_select_native(target, fallback) or self._country_click_option(target, fallback):
            return self._country_accept(field, country, want, fallback, "not-listed")
        return False

    def _country_select_native(self, target, choice: str) -> bool:
        try:
            target.select_option(label=choice, timeout=4_000)
            self.page.wait_for_timeout(150)
            return True
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_select_native")
        try:
            from ..probe import eval_deep

            return bool(eval_deep(
                target,
                r"""
                (el, wanted) => {
                  const clean = v => String(v || '').replace(/\s+/g, ' ').trim();
                  const option = [...(el.options || [])].find(
                    o => clean(o.text) === clean(wanted)
                  );
                  if (!option) return false;
                  el.value = option.value;
                  option.selected = true;
                  el.dispatchEvent(new Event('input', {bubbles: true}));
                  el.dispatchEvent(new Event('change', {bubbles: true}));
                  return true;
                }
                """,
                choice,
                default=False,
            ))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_select_native.assign")
            return False

    def _country_live_options(self, target, field) -> list[str]:
        """Every row this control offers, opening it if that is what it takes."""
        known = [str(item) for item in (getattr(field, "options", None) or []) if str(item).strip()]
        if known:
            return known
        try:
            discovered = self._discover_live_options(field)
            if discovered:
                return [str(item) for item in discovered if str(item).strip()]
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_live_options")
        try:
            return list(self._visible_dropdown_option_texts())
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_live_options.visible")
            return []

    def _country_click_option(self, target, choice: str) -> bool:
        try:
            return bool(self._click_visible_dropdown_choice(target, choice, [choice]))
        except Exception as _obs_exc:  # noqa: BLE001
            obs.swallowed(_obs_exc, "_country_click_option")
            return False

    def _country_type_and_pick(self, target, field, country: Country, want: str) -> bool:
        """Open the control, type where the focus lands, click the row.

        These widgets layer two controls: the one extraction found and the
        widget's OWN search box, which exists only while the list is open and
        takes the focus when it opens. Keys go to the focused element, which is
        the box a person types into.
        """
        for term in search_terms(country, want=want):
            try:
                target.click(timeout=4_000, force=True)
                self.page.wait_for_timeout(320)
                self.page.keyboard.type(term, delay=55)
                self.page.wait_for_timeout(650)
                options = self._wait_for_real_dropdown_options(1800)
                if not options:
                    continue
                choice = pick_option(country, options, want=want)
                if choice is None:
                    continue
                if not self._country_click_option(target, choice):
                    continue
                self.page.wait_for_timeout(350)
                if self._country_committed(target, country, want):
                    return self._country_accept(field, country, want, choice, f"typed:{term}")
            except Exception as _obs_exc:  # noqa: BLE001
                obs.swallowed(_obs_exc, "_country_type_and_pick")
                continue
        return False
