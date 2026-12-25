"""The applicant's country, as the world's forms actually spell it.

One reader for every phone/country probe, in Python and in the browser. The
country itself is data: it comes from the applicant's profile
(``app/applicant.py``) and its names from ``app/defaults/countries.json``.

WHAT MAKES IT STABLE. A country list does not only show a name; each row
CARRIES one. The option value is the ISO code ("TR"), the alpha-3 ("TUR"), the
UN number ("792") or the dial code ("90"), and none of those change with the
page's language. So the value is asked first and the name second.

The country of residence and the country of the phone number are asked apart:
they are usually one, but a number can come from somewhere else.
"""

from __future__ import annotations

import json
import re

from app import applicant

#: A row whose value is an ISO alpha-2 code -- what makes a translated country
#: list answerable at all.
_ISO2_RX = re.compile(r"^[A-Za-z]{2}$")


def is_home_country(text: str = "", value: str = "") -> bool:
    """Is this option row the applicant's country? Its value speaks first."""
    return applicant.home().is_row(text, value)


def is_phone_country(text: str = "", value: str = "") -> bool:
    """Is this row the country of the applicant's phone number?"""
    return applicant.phone_country().is_row(text, value)


def dial() -> str:
    """The digits of the applicant's dial code ("90")."""
    return applicant.phone_country().dial


def dial_search_terms() -> tuple[str, ...]:
    """What to type into a dial-code search, most likely row first."""
    item = applicant.phone_country()
    return tuple(dict.fromkeys(x for x in (item.dial_code, item.english, item.name) if x))


def values_are_iso_countries(values) -> bool:
    """Does this list identify its rows by ISO code rather than by words?"""
    rows = [str(value or "").strip() for value in (values or [])]
    rows = [row for row in rows if row]
    if len(rows) < 30:
        return False
    coded = sum(1 for row in rows if _ISO2_RX.match(row))
    return coded >= len(rows) * 0.8


def home_country_js(*, phone: bool = False) -> str:
    """The same verdict, in the browser: ``isHomeCountry(text, value)``.

    Also defines the dial-code tests the phone probes share, so no script
    carries a country's number of its own:

    ``homeDial``       the digits ("90")
    ``dialWord(v)``    "90" / "+90" as a word of its own
    ``dialPlus(v)``    "+90" with its plus sign
    ``dialAnywhere(v)`` the digits not glued to other digits
    """
    item = applicant.phone_country() if phone else applicant.home()
    number = item.dial_pattern
    shared = "true" if item.shared_dial else "false"
    return (
        r"const __hcNames=new RegExp(" + json.dumps(item.name_pattern) + r");"
        r"const __hcValue=new RegExp(" + json.dumps(item.value_pattern) + r",'i');"
        r"const __hcClean=v=>String(v==null?'':v).replace(/\s+/g,' ').trim();"
        r"const __hcNorm=v=>__hcClean(v).normalize('NFKD')"
        r".replace(/[̀-ͯ]/g,'').toLowerCase();"
        r"const homeDial=" + json.dumps(item.dial) + r",homeIso=" + json.dumps(item.iso2.lower()) + r";"
        r"const dialWord=v=>new RegExp(" + json.dumps(rf"\+?\s*(?<!\d){number}\b") + r").test(__hcClean(v));"
        r"const dialPlus=v=>new RegExp(" + json.dumps(rf"\+\s*{number}\b") + r").test(__hcClean(v));"
        r"const dialAnywhere=v=>new RegExp(" + json.dumps(rf"(^|\D)\+?\s*{number}(\D|$)") + r").test(__hcClean(v));"
        r"const isHomeCountry=(text,value)=>{"
        r"const raw=__hcClean(value);"
        r"const shown=__hcClean(text);"
        r"const named=__hcNames.test(__hcNorm(shown));"
        # Bare dial digits under another country's name are a row number.
        r"if(raw&&__hcValue.test(raw)&&!(raw===homeDial&&/\p{L}{3}/u.test(shown)&&!named))return true;"
        r"if(dialPlus(shown)&&(!" + shared + r"||named))return true;"
        r"return named;"
        r"};"
    )
