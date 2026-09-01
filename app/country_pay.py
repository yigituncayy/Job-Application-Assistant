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


# ---------------------------------------------------------------------------
# Currency requested by the question, which is not always the country's own
# ---------------------------------------------------------------------------
#
# Observed failure: a Poland role asked "What is your expected monthly salary
# (in EUR)?" and the engine answered 7500 -- the PLN policy figure -- into a
# field labelled EUR. 7500 PLN is about 1750 EUR, so the application claimed a
# figure over four times the intended one.
#
# The pay table is deliberately denominated in each country's own currency so
# a numeric-only field stays executable. That is right for a field that does
# not name a currency, and wrong the moment one does.

#: Indicative units per 1 EUR. These are policy-grade, not live FX: the table
#: exists to keep a converted figure in the right ORDER OF MAGNITUDE, which is
#: the difference between a plausible ask and a nonsensical one. Rates drift;
#: TRY especially, so revisit it if Turkish figures start looking wrong.
EUR_RATES: dict[str, float] = {
    "EUR": 1.0,
    "USD": 1.08,
    "GBP": 0.85,
    "CHF": 0.95,
    "PLN": 4.30,
    "CZK": 25.0,
    "HUF": 395.0,
    "RON": 4.97,
    "BGN": 1.9558,   # pegged
    "BAM": 1.9558,   # pegged
    "DKK": 7.46,     # pegged
    "SEK": 11.3,
    "NOK": 11.5,
    "ISK": 150.0,
    "RSD": 117.0,
    "MKD": 61.5,
    "ALL": 100.0,
    "TRY": 38.0,
    "UAH": 45.0,
    "AMD": 420.0,
    "AZN": 1.84,
    "BYN": 3.50,
    "GEL": 2.95,
    "MDL": 19.5,
}

#: Symbols and local names that identify a currency inside a question label.
#: Longest match wins, so "zl" cannot shadow "zloty".
_CURRENCY_MARKERS: dict[str, tuple[str, ...]] = {
    "EUR": ("eur", "euro", "euros", "€"),
    "USD": ("usd", "dollar", "dollars", "us$", "$"),
    "GBP": ("gbp", "pound", "pounds", "sterling", "£"),
    "CHF": ("chf", "swiss franc", "franken"),
    "PLN": ("pln", "zloty", "zlotych", "zl", "zł"),
    "CZK": ("czk", "koruna", "korun", "kc", "kč"),
    "HUF": ("huf", "forint", "ft"),
    "RON": ("ron", "leu", "lei"),
    "BGN": ("bgn", "lev", "leva"),
    "DKK": ("dkk", "danish krone"),
    "SEK": ("sek", "swedish krona", "kronor"),
    "NOK": ("nok", "norwegian krone"),
    "ISK": ("isk", "icelandic krona"),
    "TRY": ("try", "tl", "lira", "turkish lira"),
    "UAH": ("uah", "hryvnia"),
    "GEL": ("gel", "lari"),
    "MDL": ("mdl", "moldovan leu"),
}


#: Currencies outside Europe that a role may still quote in. They carry no
#: rate on purpose for the rarer ones: the point is that the question is
#: RECOGNISED as naming a currency, so an unconvertible one makes the caller
#: decline instead of typing a European figure into it. Found by a Tokyo role
#: asking "(in JPY)" and receiving 2900 -- the default EUR monthly figure,
#: worth about 18 EUR once read as yen.
_EXTRA_CODES: frozenset[str] = frozenset({
    "JPY", "CAD", "AUD", "NZD", "CNY", "HKD", "SGD", "KRW", "INR", "IDR",
    "MYR", "THB", "PHP", "VND", "TWD", "PKR", "BDT", "LKR", "NPR",
    "RUB", "KZT", "UZS", "AED", "SAR", "QAR", "KWD", "BHD", "OMR", "JOD",
    "ILS", "EGP", "MAD", "TND", "DZD", "NGN", "KES", "GHS", "ZAR", "ETB",
    "BRL", "MXN", "ARS", "CLP", "COP", "PEN", "UYU", "CRC", "DOP",
})


def known_currency_codes() -> frozenset[str]:
    """Every code the detector recognises, whether or not it has a rate."""
    return frozenset(EUR_RATES) | _EXTRA_CODES | frozenset(_CURRENCY_MARKERS)


def currency_in_question(text: str) -> str:
    """The currency a question explicitly asks for, or "" when it names none.

    Only an explicit mention counts. A bare "expected salary" field must stay
    unconverted so the country's own denomination is used, which is what makes
    a numeric-only ATS input executable in the first place.
    """
    probe = _normalize(text)
    raw = str(text or "").casefold()
    best_code, best_len = "", 0
    for code, markers in _CURRENCY_MARKERS.items():
        for marker in markers:
            if marker in {"€", "$", "£", "zł", "kč"}:
                hit = marker in raw
            else:
                hit = re.search(rf"(?:^|\s){re.escape(marker)}(?:$|\s)", probe) is not None
            if hit and len(marker) > best_len:
                best_code, best_len = code, len(marker)
    if best_code:
        return best_code

    # No named marker matched. Fall back to a bare ISO code, checked against a
    # known list so an ordinary three-letter word cannot be mistaken for one.
    for token in re.findall(r"\b[A-Za-z]{3}\b", str(text or "")):
        code = token.upper()
        if code in _EXTRA_CODES or code in EUR_RATES:
            return code
    return ""


def convert(amount: int, source: str, target: str) -> int | None:
    """Convert between two table currencies, or None when either is unknown.

    None is a deliberate outcome, not a failure to handle: the caller must
    then decline to answer rather than typing an unconverted figure into a
    field denominated in something else. Asking is cheap; a salary expectation
    off by a factor of four is not.
    """
    source = (source or "").upper()
    target = (target or "").upper()
    if not source or not target:
        return None
    if source == target:
        return int(amount)
    source_rate = EUR_RATES.get(source)
    target_rate = EUR_RATES.get(target)
    if not source_rate or not target_rate:
        return None
    return int(round(amount / source_rate * target_rate))


def round_for_currency(amount: int, currency: str, *, monthly: bool) -> int:
    """Round a converted figure the way that currency is normally quoted."""
    if monthly:
        if currency in _COARSE_MONTHLY:
            step = 5_000
        elif currency in _MEDIUM_MONTHLY:
            step = 100
        else:
            step = 50
    else:
        step = 50_000 if currency in _COARSE_MONTHLY else (
            1_000 if currency in _MEDIUM_MONTHLY else 500
        )
    return max(step, int(round(amount / step) * step))
