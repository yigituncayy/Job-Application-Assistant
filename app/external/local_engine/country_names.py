"""The applicant's country, as the world's forms actually spell it.

WHY THIS FILE EXISTS.

"Türkiye" was written into four different regexes, each with a different set
of languages:

    account_flow.py   /turkey|turkiye|turquia|turkei|turquie|turchia/
    phone.py (x2)     /(turkey|turkiye|turquia|türkiye)/i
    option_matching   {"turkiye", "turkey", "turquia", "turkei"}

None of them knew the Dutch "Turkije", so on synergiecareers.be the phone
widget's country select -- found, read, 249 options -- matched nothing and the
number stayed under Belgium's +32. Every new language was a new bug in a
different file.

WHAT MAKES IT STABLE.

A country list does not only show a name; each row CARRIES one. The option
value is the ISO code ("TR"), the alpha-3 ("TUR"), the UN number ("792") or
the dial code ("90"), and none of those change with the page's language. So
the value is asked first and the name second, and the names live here, once.
"""

from __future__ import annotations

import re

from .utils import normalize_text

#: The country's name in the languages application forms are written in.
#: Folded the way both sides normalise (NFKD, accents dropped, lowercase), so
#: "Türkei" is stored as "turkei" -- the JS does the same fold before matching.
TURKIYE_NAMES: tuple[str, ...] = (
    # English / the country's own name
    "turkiye", "turkey", "turkiye cumhuriyeti", "republic of turkiye",
    "republic of turkey",
    # Germanic
    "turkije",      # nl
    "turkei",       # de
    "tyrkiet",      # da
    "tyrkia",       # no
    "turkiet",      # sv
    "tyrkland",     # is
    # Romance
    "turquie",      # fr
    "turchia",      # it
    "turquia",      # es / pt / ca
    "turcia",       # ro
    # Slavic / Baltic / Finno-Ugric
    "turcja",       # pl
    "turecko",      # cs / sk
    "turska",       # hr / sr / bs / sl
    "turcija",      # lv
    "turkija",      # lt
    "turkki",       # fi
    "torokorszag",  # hu
    "turgi",        # et
    # Non-latin scripts: lowercased, not folded
    "τουρκια", "τουρκία",   # el
    "турция",               # ru / bg
    "туреччина",            # uk
    "تركيا",                # ar
)

#: What a country row's VALUE says when the row is Türkiye, in any language:
#: ISO alpha-2/alpha-3, the UN numeric code, the dial code, a locale tag.
TURKIYE_VALUE_RX = re.compile(
    r"^\s*\+?\s*(?:tr|tur|792|90)(?:[-_](?:tr|TR))?\s*$", re.I
)

#: A row whose value is an ISO alpha-2 code -- what makes a translated country
#: list answerable at all.
_ISO2_RX = re.compile(r"^[A-Za-z]{2}$")


def turkiye_name_alternation() -> str:
    """Regex alternation of the names, longest first, for a JS ``RegExp``."""
    ordered = sorted(set(TURKIYE_NAMES), key=lambda name: (-len(name), name))
    return "|".join(re.escape(name).replace(r"\ ", r"\s+") for name in ordered)


def turkiye_value_pattern() -> str:
    """Source of the value test, for the same ``RegExp`` in the browser."""
    return r"^\s*\+?\s*(?:tr|tur|792|90)(?:[-_]tr)?\s*$"


def is_turkiye_option(text: str = "", value: str = "") -> bool:
    """Is this option row the applicant's country? Its value speaks first."""
    if value and TURKIYE_VALUE_RX.match(str(value)):
        return True
    if re.search(r"\+\s*90\b", str(text or "")):
        return True
    probe = normalize_text(text)
    if not probe:
        return False
    return any(
        re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", probe)
        for name in TURKIYE_NAMES
    )


def values_are_iso_countries(values) -> bool:
    """Does this list identify its rows by ISO code rather than by words?"""
    rows = [str(value or "").strip() for value in (values or [])]
    rows = [row for row in rows if row]
    if len(rows) < 30:
        return False
    coded = sum(1 for row in rows if _ISO2_RX.match(row))
    return coded >= len(rows) * 0.8


def turkiye_js() -> str:
    """The same verdict, in the browser: ``isTurkiye(text, value)``.

    Every phone/country probe used to carry its own inline regex, which is
    how four of them ended up knowing four different sets of languages. They
    prepend this instead, so a name added above reaches all of them.
    """
    return (
        r"const __trNames=/(?<![a-z])(?:" + turkiye_name_alternation() + r")(?![a-z])/;"
        r"const __trValue=/" + turkiye_value_pattern() + r"/i;"
        r"const __trClean=v=>String(v==null?'':v).replace(/\s+/g,' ').trim();"
        r"const __trNorm=v=>__trClean(v).normalize('NFKD')"
        r".replace(/[̀-ͯ]/g,'').toLowerCase();"
        r"const isTurkiye=(text,value)=>{"
        r"const raw=__trClean(value);"
        r"if(raw&&__trValue.test(raw))return true;"
        r"const shown=__trClean(text);"
        r"if(/\+\s*90\b/.test(shown))return true;"
        r"return __trNames.test(__trNorm(shown));"
        r"};"
    )
