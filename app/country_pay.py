"""The applicant's country-local pay policy - one table, both engines.

The external ATS engine has carried a per-country annual-gross target since
V74.  Easy Apply carried a single EUR pair in ``config.json`` instead, so a
Madrid role and a Prague role were both offered 34800 EUR.  The table lives
here now and both engines read it, so editing a country's figure reaches both
paths instead of only the one that was edited.

These are APPLICANT POLICY values, not inferred market medians: deliberately
low, above a plausible full-time wage floor, in the local currency so a
numeric-only ATS field stays executable.

Not to be confused with ``app/external/salary_policy.py``, which is the
Shortlist prefill policy (Turkiye vs a flat Europe default, driven by
``external_config.json``) and is a separate path.

``app/external/local_engine/ai/form_agent_v2.py`` keeps its own
``_LOW_SALARY_ANNUAL`` / ``_EUROPE_COUNTRY_ALIASES`` names bound to these, so
nothing in the external path changes.  Deliberately stdlib-only, so importing
it pulls neither engine into the other.
"""

from __future__ import annotations

import re
import unicodedata

#: Fallback when the role's country cannot be resolved. Matches the value the
#: external engine has always used for an unrecognised country.
DEFAULT_ANNUAL_SALARY: tuple[int, str] = (28_000, "EUR")

#: Currencies whose monthly figures are rounded to a coarser step, because a
#: 3-significant-figure amount in HUF or TRY reads as a typo.
_COARSE_MONTHLY = {"HUF", "ISK", "RSD", "AMD", "UAH", "TRY", "ALL", "MKD"}
_MEDIUM_MONTHLY = {"CZK", "DKK", "NOK", "SEK", "PLN", "RON", "BGN", "MDL",
                   "GEL", "AZN", "BYN"}


COUNTRY_ANNUAL_SALARY: dict[str, tuple[int, str]] = {
    "albania": (1_500_000, "ALL"),
    "andorra": (24_000, "EUR"),
    "armenia": (4_800_000, "AMD"),
    "austria": (33_000, "EUR"),
    "azerbaijan": (24_000, "AZN"),
    "belarus": (30_000, "BYN"),
    "belgium": (34_000, "EUR"),
    "bosnia and herzegovina": (30_000, "BAM"),
    "bulgaria": (36_000, "BGN"),
    "croatia": (20_000, "EUR"),
    "cyprus": (23_000, "EUR"),
    "czechia": (600_000, "CZK"),
    "denmark": (300_000, "DKK"),
    "estonia": (24_000, "EUR"),
    "finland": (32_000, "EUR"),
    "france": (30_000, "EUR"),
    "georgia": (36_000, "GEL"),
    "germany": (34_000, "EUR"),
    "greece": (18_000, "EUR"),
    "hungary": (8_400_000, "HUF"),
    "iceland": (6_600_000, "ISK"),
    "ireland": (34_000, "EUR"),
    "italy": (26_000, "EUR"),
    "kazakhstan": (6_000_000, "KZT"),
    "kosovo": (18_000, "EUR"),
    "latvia": (20_000, "EUR"),
    "liechtenstein": (55_000, "CHF"),
    "lithuania": (23_000, "EUR"),
    "luxembourg": (36_000, "EUR"),
    "malta": (22_000, "EUR"),
    "moldova": (240_000, "MDL"),
    "monaco": (35_000, "EUR"),
    "montenegro": (18_000, "EUR"),
    "netherlands": (34_000, "EUR"),
    "north macedonia": (900_000, "MKD"),
    "norway": (450_000, "NOK"),
    "poland": (90_000, "PLN"),
    "portugal": (19_000, "EUR"),
    "romania": (84_000, "RON"),
    "russia": (1_200_000, "RUB"),
    "san marino": (25_000, "EUR"),
    "serbia": (1_800_000, "RSD"),
    "slovakia": (18_000, "EUR"),
    "slovenia": (22_000, "EUR"),
    "spain": (25_000, "EUR"),
    "sweden": (330_000, "SEK"),
    "switzerland": (60_000, "CHF"),
    "turkiye": (1_200_000, "TRY"),  # 100.000 TL/ay
    "ukraine": (480_000, "UAH"),
    "united kingdom": (30_000, "GBP"),
    "vatican city": (30_000, "EUR"),
}


COUNTRY_ALIASES: dict[str, tuple[str, ...]] = {
    "albania": ("albania", "tirana"),
    "andorra": ("andorra",),
    "armenia": ("armenia", "yerevan"),
    "austria": ("austria", "osterreich", "österreich", "vienna", "wien"),
    "azerbaijan": ("azerbaijan", "baku"),
    "belarus": ("belarus", "minsk"),
    "belgium": ("belgium", "belgie", "belgië", "brussels", "antwerp"),
    "bosnia and herzegovina": ("bosnia", "herzegovina", "sarajevo"),
    "bulgaria": ("bulgaria", "sofia"),
    "croatia": ("croatia", "zagreb"),
    "cyprus": ("cyprus", "nicosia", "limassol", "larnaca", "paphos"),
    "czechia": ("czechia", "czech republic", "prague", "praha", "brno"),
    "denmark": ("denmark", "danmark", "copenhagen"),
    "estonia": ("estonia", "tallinn"),
    "finland": ("finland", "helsinki"),
    "france": ("france", "paris", "lyon"),
    "georgia": ("georgia", "tbilisi"),
    "germany": ("germany", "deutschland", "berlin", "hamburg", "munich", "munchen", "münchen", "frankfurt"),
    "greece": ("greece", "athens", "thessaloniki"),
    "hungary": ("hungary", "budapest"),
    "iceland": ("iceland", "reykjavik"),
    "ireland": ("ireland", "dublin", "cork", "galway", "limerick"),
    "italy": ("italy", "italia", "milan", "milano", "rome", "roma"),
    "kazakhstan": ("kazakhstan", "almaty", "astana"),
    "kosovo": ("kosovo", "pristina"),
    "latvia": ("latvia", "riga"),
    "liechtenstein": ("liechtenstein", "vaduz"),
    "lithuania": ("lithuania", "vilnius", "kaunas"),
    "luxembourg": ("luxembourg",),
    "malta": ("malta", "valletta"),
    "moldova": ("moldova", "chisinau", "chișinău"),
    "monaco": ("monaco",),
    "montenegro": ("montenegro", "podgorica"),
    "netherlands": ("netherlands", "nederland", "amsterdam", "rotterdam", "utrecht", "eindhoven"),
    "north macedonia": ("north macedonia", "macedonia", "skopje"),
    "norway": ("norway", "norge", "oslo"),
    "poland": ("poland", "polska", "warsaw", "krakow", "kraków", "wroclaw", "wrocław"),
    "portugal": ("portugal", "lisbon", "lisboa", "porto"),
    "romania": ("romania", "bucharest", "bucuresti", "cluj"),
    "russia": ("russia", "moscow", "saint petersburg", "st petersburg"),
    "san marino": ("san marino",),
    "serbia": ("serbia", "belgrade", "beograd"),
    "slovakia": ("slovakia", "bratislava"),
    "slovenia": ("slovenia", "ljubljana"),
    "spain": ("spain", "espana", "españa", "madrid", "barcelona", "valencia"),
    "sweden": ("sweden", "sverige", "stockholm", "gothenburg"),
    "switzerland": ("switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "basel"),
    "turkiye": ("turkiye", "türkiye", "turkey", "istanbul", "ankara", "izmir", "bursa", "kocaeli", "gebze"),
    "ukraine": ("ukraine", "kyiv", "kiev", "lviv"),
    "united kingdom": ("united kingdom", "great britain", "england", "scotland", "wales", "northern ireland", "london", "manchester", "birmingham", "edinburgh", "glasgow"),
    "vatican city": ("vatican", "vatican city"),
}


def _normalize(value: str) -> str:
    """Accent-folded, punctuation-free text - the form the aliases are in."""
    raw = unicodedata.normalize("NFKD", str(value or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.casefold().replace("ı", "i")
    raw = re.sub(r"[^a-z0-9+]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def country_of(location: str) -> str:
    """The table key for a job location, or "" when it is not decidable.

    Whole-word matching only, and an ambiguous location (two countries at the
    same alias length) resolves to nothing rather than to a guess - quoting
    Prague money for a Madrid role is worse than asking.
    """
    probe = _normalize(location)
    if not probe:
        return ""
    matches = [
        (len(_normalize(alias)), canonical)
        for canonical, alias_list in COUNTRY_ALIASES.items()
        for alias in alias_list
        if re.search(rf"(?:^|\s){re.escape(_normalize(alias))}(?:$|\s)", probe)
    ]
    if not matches:
        return ""
    strongest = max(score for score, _ in matches)
    hits = {canonical for score, canonical in matches if score == strongest}
    return next(iter(hits)) if len(hits) == 1 else ""


def annual_for(country: str) -> tuple[int, str]:
    """(annual gross, currency) for a table key, falling back to the default."""
    return COUNTRY_ANNUAL_SALARY.get(country, DEFAULT_ANNUAL_SALARY)


def monthly_from_annual(annual: int, currency: str) -> int:
    """A twelfth of the annual figure, rounded the way that currency is quoted."""
    if currency in _COARSE_MONTHLY:
        step = 5_000
    elif currency in _MEDIUM_MONTHLY:
        step = 100
    else:
        step = 50
    return max(step, int(round((annual / 12) / step) * step))
