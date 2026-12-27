"""The applicant's country-local pay policy - one table, both engines.

The external ATS engine has carried a per-country annual-gross target since
V74.  Easy Apply carried a single EUR pair in ``config.json`` instead, so a
Madrid role and a Prague role were both offered 34800 EUR.  The table lives
here now and both engines read it, so editing a country's figure reaches both
paths instead of only the one that was edited.

These are defaults, not market medians; ``salary_policy`` in my_settings.json
replaces any of them (see ``_own_figures``). They are deliberately low, above a plausible full-time wage floor, in the local currency so a
numeric-only ATS field stays executable.

Not to be confused with ``app/external/salary_policy.py``, which is the
Shortlist prefill policy (home vs a flat Europe default, driven by
``external_config.json``) and is a separate path.

``app/external/local_engine/ai/form_agent_v2.py`` keeps its own
``_LOW_SALARY_ANNUAL`` / ``_EUROPE_COUNTRY_ALIASES`` names bound to these, so
nothing in the external path changes.  Importing it pulls neither engine into
the other.
"""

from __future__ import annotations

import functools
import math
import re
import unicodedata

#: Fallback when the role's country cannot be resolved. Matches the value the
#: external engine has always used for an unrecognised country.
DEFAULT_ANNUAL_SALARY: tuple[int, str] = (41_500, "EUR")  # roughly the median EU work-permit minimum (2026)

#: Currencies whose monthly figures are rounded to a coarser step, because a
#: 3-significant-figure amount in HUF or TRY reads as a typo.
_COARSE_MONTHLY = {"HUF", "ISK", "RSD", "AMD", "UAH", "TRY", "ALL", "MKD"}
_MEDIUM_MONTHLY = {"CZK", "DKK", "NOK", "SEK", "PLN", "RON", "BGN", "MDL", "AED",
                   "GEL", "AZN", "BYN"}


# THE FLOOR IS THE WORK PERMIT. An applicant from abroad needs a work permit,
# and each permit has a statutory minimum salary; an expectation below it asks the employer for a hire it cannot
# sponsor. Germany: the EU Blue Card needs EUR 50,700 in 2026, the table said
# 44,000. Each figure below is the 2026 standard minimum of the permit
# they would use (EU Blue Card unless a national skilled route is the usual one),
# rounded up a little; where the old figure was already above it, it stays.
# Sources (checked 2026-11-16): arbeitsagentur.de (DE), IND via Grant Thornton
# (NL HSM under 30: EUR 4,357/month), DETE/citizensinformation.ie (IE CSEP),
# UDI (NO bachelor), ep-advisory.com and routeeuropa.com aggregates for the
# rest; CEE figures there are partly derived (1.5x average wage).
COUNTRY_ANNUAL_SALARY: dict[str, tuple[int, str]] = {
    "albania": (2_000_000, "ALL"),
    "andorra": (31_000, "EUR"),
    "armenia": (6_200_000, "AMD"),
    "austria": (56_000, "EUR"),        # Blue Card 55,678 (incl. 13th/14th)
    "azerbaijan": (31_000, "AZN"),
    "belarus": (39_000, "BYN"),
    "belgium": (57_000, "EUR"),        # Blue Card Brussels 56,976; regions in _REGIONAL_FLOORS
    "bosnia and herzegovina": (39_000, "BAM"),
    "bulgaria": (25_000, "EUR"),       # euro since 2026; Blue Card ~1.5x average (~24,600)
    "croatia": (36_500, "EUR"),        # Blue Card ~36,288
    "cyprus": (44_000, "EUR"),         # Blue Card 43,632
    "czechia": (890_000, "CZK"),       # Blue Card CZK 73,823/month
    "denmark": (552_000, "DKK"),       # Pay Limit Scheme DKK 552,000
    "estonia": (38_000, "EUR"),        # Blue Card 37,656
    "finland": (47_500, "EUR"),        # specialist / Blue Card EUR 3,937/month
    "france": (59_500, "EUR"),         # Blue Card 59,373 (Talent salarie qualifie needs a French master's)
    "georgia": (47_000, "GEL"),
    "germany": (51_000, "EUR"),        # Blue Card 50,700
    "greece": (32_500, "EUR"),         # Blue Card 31,919 (last published)
    "hungary": (12_100_000, "HUF"),    # Blue Card HUF 12,012,576
    "iceland": (8_600_000, "ISK"),
    "ireland": (44_000, "EUR"),        # Critical Skills permit 40,904 (already above)
    "italy": (36_500, "EUR"),          # Blue Card ~33,500-36,279
    "kazakhstan": (7_800_000, "KZT"),
    "kosovo": (23_000, "EUR"),
    "latvia": (33_000, "EUR"),         # Blue Card 32,676
    "liechtenstein": (72_000, "CHF"),
    "lithuania": (38_000, "EUR"),      # Blue Card ~38,000
    "luxembourg": (66_000, "EUR"),     # Blue Card 65,652
    "malta": (39_000, "EUR"),          # Blue Card ~38,600
    "moldova": (310_000, "MDL"),
    "monaco": (46_000, "EUR"),
    "montenegro": (23_000, "EUR"),
    "netherlands": (53_000, "EUR"),    # highly skilled migrant under 30: EUR 4,357/month x 12
    "north macedonia": (1_170_000, "MKD"),
    "norway": (580_000, "NOK"),        # skilled worker (bachelor) NOK 545,400 (already above)
    "poland": (161_000, "PLN"),        # Blue Card PLN 13,355/month
    "portugal": (30_500, "EUR"),       # Blue Card EUR 2,157/month, 14 salaries
    "romania": (118_000, "RON"),       # Blue Card ~RON 110,000-117,000
    "russia": (1_600_000, "RUB"),
    "san marino": (32_000, "EUR"),
    "serbia": (2_300_000, "RSD"),
    "slovakia": (24_000, "EUR"),       # Blue Card ~23,300
    "slovenia": (31_000, "EUR"),       # Blue Card ~30,432
    "spain": (41_500, "EUR"),          # Blue Card 41,356 (June 2026)
    "sweden": (430_000, "SEK"),        # work permit SEK 34,470/month (already above)
    "switzerland": (78_000, "CHF"),
    "turkiye": (1_100_000, "TRY"),
    # Dubai / UAE (user, 2026-11-16). No statutory minimum for an employment
    # visa (the employer sponsors it); adverts quote AED per month, tax free.
    # 14,000 AED/month: low for a systems/network role there, above entry level.
    "united arab emirates": (168_000, "AED"),
    "ukraine": (620_000, "UAH"),
    "united kingdom": (42_000, "GBP"), # Skilled Worker GBP 41,700
    "vatican city": (39_000, "EUR"),
    # North America. The table was Europe-only, so a New York role resolved to
    # nothing and was quoted DEFAULT_ANNUAL_SALARY -- 28000, read by the
    # employer as dollars, which is a European figure in an American field.
    # These two are on the same doctrine as the rest: deliberately low for
    # their own market, well above its full-time wage floor.
    "canada": (78_000, "CAD"),
    # The applicant's own figure for the US market: a junior/mid support and
    # systems role, asked for in the currency of the advert.
    "united states": (60_000, "USD"),
    # Australia (user, 2026-10-20). Annual base salary in AUD, superannuation
    # (12 %) on top -- Australian adverts quote "base + super" or a "package";
    # a package question is answered by policy_compensation with super added.
    "australia": (88_000, "AUD"),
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
    "finland": ("finland", "suomi", "helsinki", "espoo", "tampere", "turku", "oulu", "vantaa", "jyvaskyla"),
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
    "united arab emirates": ("united arab emirates", "uae", "u.a.e", "emirates", "dubai", "abu dhabi", "sharjah",
                             "ajman", "ras al khaimah", "fujairah", "jebel ali"),
    "ukraine": ("ukraine", "kyiv", "kiev", "lviv"),
    "united kingdom": ("united kingdom", "great britain", "england", "scotland", "wales", "northern ireland", "london", "manchester", "birmingham", "edinburgh", "glasgow"),
    "vatican city": ("vatican", "vatican city"),
    # North American aliases carry city and state/province names because an
    # ATS commonly writes "Austin, TX" or "Toronto, ON" with no country at all.
    # Deliberately absent: two-letter state codes (IN, OR, ME, HI are ordinary
    # words), "georgia" (a country in this same table -- "Atlanta, Georgia,
    # United States" still resolves, because the longest alias wins), and
    # "san jose" (San Jose, Costa Rica). "london" is left with the United
    # Kingdom on purpose: London, Ontario ties on alias length, and a tie
    # across two countries declines rather than guesses.
    "canada": (
        "canada", "toronto", "vancouver", "montreal", "ottawa", "calgary",
        "edmonton", "winnipeg", "halifax", "mississauga", "ontario",
        "quebec", "british columbia", "alberta", "manitoba", "saskatchewan",
        "nova scotia", "new brunswick",
        # A LinkedIn advert writes "Burnaby, BC" and stops there, and the
        # province code cannot be an alias -- ON, BC and QC are ordinary
        # words, exactly as IN and OR are for the United States. So the CITY
        # has to carry it, and only cities that belong to no other country on
        # this list are added. Deliberately absent: Niagara Falls and Windsor
        # (both also straddle or repeat on the US side), Waterloo (Belgium),
        # Victoria (Australia), Surrey and Scarborough (United Kingdom), and
        # London, which stays with the United Kingdom on purpose.
        "brampton", "burnaby", "etobicoke", "gatineau", "guelph",
        "kitchener", "laval", "markham", "north york", "oshawa",
        "quebec city", "regina", "richmond hill", "saskatoon", "sherbrooke",
        "kelowna", "abbotsford", "barrie",
        "newfoundland", "labrador", "prince edward island",
        "yukon", "nunavut", "northwest territories",
    ),
    # "New South Wales" must outrank the United Kingdom's "wales": the longer
    # alias wins, so the state names are listed whole.
    "australia": (
        "australia", "sydney", "melbourne", "brisbane", "perth", "adelaide",
        "canberra", "hobart", "darwin", "gold coast", "sunshine coast",
        "parramatta", "north sydney", "macquarie park", "geelong", "wollongong",
        "townsville", "cairns", "toowoomba", "ballarat", "bendigo", "launceston",
        "new south wales", "queensland", "western australia", "south australia",
        "tasmania", "northern territory", "australian capital territory",
    ),
    "united states": (
        "united states", "united states of america", "usa", "u s a", "us",
        "new york", "new york city", "brooklyn", "manhattan",
        "san francisco", "bay area", "silicon valley", "los angeles",
        "chicago", "boston", "seattle", "austin", "atlanta", "denver",
        "dallas", "houston", "san diego", "phoenix", "philadelphia",
        "washington dc", "miami", "minneapolis", "raleigh", "charlotte",
        "columbus", "detroit", "pittsburgh", "salt lake city", "nashville",
        "tampa", "orlando", "california", "texas", "florida", "new jersey",
        "massachusetts", "virginia", "illinois", "arizona", "colorado",
        "pennsylvania", "ohio", "michigan", "north carolina", "washington",
    ),
}


@functools.lru_cache(maxsize=16384)
def _normalize(value: str) -> str:
    """Accent-folded, punctuation-free text - the form the aliases are in."""
    raw = unicodedata.normalize("NFKD", str(value or ""))
    raw = "".join(ch for ch in raw if not unicodedata.combining(ch))
    raw = raw.casefold().replace("ı", "i")
    raw = re.sub(r"[^a-z0-9+]+", " ", raw)
    return re.sub(r"\s+", " ", raw).strip()


@functools.lru_cache(maxsize=8192)
def country_of(location: str) -> str:
    """The table key for a job location, or "" when it is not decidable.

    Whole-word matching only, and an ambiguous location (two countries at the
    same alias length) resolves to nothing rather than to a guess - quoting
    Prague money for a Madrid role is worse than asking.
    """
    probe = _normalize(location)
    if not probe:
        return ""
    # A PROVINCE/STATE CODE OUTRANKS A CITY NAME. "London, ON" is Ontario, not
    # England; "Paris, TX" is Texas. The city alias won and a Canadian advert
    # was priced in pounds (39000). Only the country's own name, written out
    # ("London, England, United Kingdom"), beats the code.
    code_country = region_code_country(location)
    if code_country:
        named = {
            canonical for canonical in COUNTRY_ALIASES
            if re.search(rf"(?:^|\s){re.escape(_normalize(canonical))}(?:$|\s)", probe)
        }
        if not named or code_country in named:
            return code_country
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


#: Province and state codes are read by SHAPE, never as words: an advert
#: writes "Montreal, QC (On-site)" or "Austin, TX" and names no country. The
#: alias list cannot carry them -- ON, IN, OR and CA are ordinary words, and
#: "in" appears in every English sentence -- but a two-letter UPPERCASE token
#: directly after a comma is a region code and nothing else.
_CA_PROVINCE_CODES = {
    "AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK",
    "YT",
}
_US_STATE_CODES = {
    "AK", "AL", "AR", "AZ", "CA", "CO", "CT", "DC", "DE", "FL", "GA", "HI",
    "IA", "ID", "IL", "IN", "KS", "KY", "LA", "MA", "MD", "ME", "MI", "MN",
    "MO", "MS", "MT", "NC", "ND", "NE", "NH", "NJ", "NM", "NV", "NY", "OH",
    "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VA", "VT", "WA",
    "WI", "WV", "WY",
}

#: "Remote", "Hybrid" and "On-site" describe the desk, not the country.
_WORK_MODE_ONLY = re.compile(
    r"^[\s(]*(remote|hybrid|on[- ]?site|anywhere|work from home)[\s)]*$", re.I
)


#: Australian state codes are three letters (NSW, VIC, QLD, TAS, ACT) and
#: belong to no other country; WA/SA/NT clash with US and Canadian codes and
#: are read only in front of "Australia" or by the city.
_AU_STATE_CODES = {"NSW", "VIC", "QLD", "TAS", "ACT"}


def region_code_country(location: str) -> str:
    """"Montreal, QC (On-site)" -> canada. "" when no code is present.

    Codes are disjoint between the two countries, so a hit is unambiguous.
    Matched on the RAW text: the casefolded form the aliases use would make
    every "on" and "in" in a sentence a province.
    """
    if re.search(r"(?:,|\s)\s*(?:NSW|VIC|QLD|TAS|ACT)(?![A-Za-z])", str(location or "")):
        return "australia"
    for code in re.findall(r",\s*([A-Z]{2})(?![A-Za-z])", str(location or "")):
        if code in _CA_PROVINCE_CODES:
            return "canada"
        if code in _US_STATE_CODES:
            return "united states"
    return ""


def resolve_country(*candidates: str) -> str:
    """The first candidate that names a country - card, advert, search box.

    LinkedIn writes the country on the card only sometimes ("Canada (Remote)"),
    writes a bare province the rest of the time ("Vancouver, BC"), and the
    search the applicant is running ("Jobs in Canada") settles what is left.
    A bare work mode is skipped rather than allowed to end the search.
    """
    for candidate in candidates:
        text = str(candidate or "").strip()
        if not text or _WORK_MODE_ONLY.match(text):
            continue
        country = country_of(text)
        if country:
            return country
    return ""


# ---------------------------------------------------------------------------
# Role pay for Canada and the United States
# ---------------------------------------------------------------------------
#
# One flat figure per country is wrong on these two markets: a Toronto help
# desk advert pays about half what a Toronto cloud role pays, and quoting the
# country number loses the job either way. Europe keeps the flat table, where
# the applicant's roles sit much closer together.
#
# Sources (September 2026): Robert Half 2026 salary guides, PayScale, Indeed
# and Glassdoor medians, the Government of Canada Job Bank, plus the 146 North
# American adverts already captured in data/linkedin_apply.db (36 of them with
# a published band). Figures are APPLICANT POLICY, not medians: the lower part
# of the market band for someone with the applicant's ~3 years, so the ask
# never prices them out and never reads as underselling.
ROLE_ANNUAL_SALARY: dict[str, dict[str, tuple[int, int]]] = {
    # role -> (junior, mid) annual gross, in the country's own currency
    "canada": {
        "help_desk": (52_000, 62_000),
        "sysadmin": (68_000, 80_000),
        "network": (70_000, 82_000),
        "security": (70_000, 85_000),
        "devops": (82_000, 95_000),
    },
    # Australia, AUD base (super on top). SEEK/Hays/Robert Half 2026 bands for
    # ~3 years, taken at the lower part like the rest of the table.
    "australia": {
        "help_desk": (65_000, 75_000),
        "sysadmin": (82_000, 92_000),
        "network": (85_000, 95_000),
        "security": (88_000, 100_000),
        "devops": (100_000, 115_000),
    },
    "united states": {
        "help_desk": (45_000, 55_000),
        "sysadmin": (62_000, 75_000),
        "network": (65_000, 80_000),
        "security": (62_000, 85_000),
        "devops": (85_000, 110_000),
    },
}

#: Read in order; the first pattern the advert title matches wins, so a
#: "Cloud Security Engineer" is security and a "Desktop Support Engineer" is
#: help desk even though both end in "Engineer".
_ROLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("help_desk",
     r"help ?desk|service ?desk|desktop support|deskside|end[- ]user|"
     r"technical support|it support|user support|"
     r"support (?:analyst|specialist|technician|engineer|agent|associate)"),
    ("devops",
     r"devops|sre\b|site reliability|platform engineer|kubernetes|"
     r"cloud (?:engineer|architect|administrator|ops)|aws engineer"),
    ("security",
     r"security|soc\b|cyber|incident response|threat|penetration"),
    ("network",
     r"network|noc\b|routing|switching|cisco|firewall engineer"),
    ("sysadmin",
     r"system(?:s)? admin|sysadmin|system(?:s)? engineer|infrastructure|"
     r"server admin|windows admin|linux admin|vmware|virtuali[sz]ation|"
     r"it admin|it engineer|it operations"),
)

#: Titles that say the POST is entry level. Anything else is answered at the
#: applicant's own level - the applicant does not ask senior money for a senior title the applicant
#: has not held.
_JUNIOR_TITLE_RE = re.compile(
    r"\b(junior|jr|entry[ -]level|graduate|trainee|apprentice|intern|"
    r"tier\s*[1i]|level\s*[1i]|l1|i)\b", re.I
)

#: Metro pay layer, kept PER COUNTRY. A New York advert and a Winnipeg advert
#: are not the same job at the same price. Scoped by country because the two
#: share city names: Cambridge, ON is not Cambridge, MA, and a Canadian help
#: desk advert was being priced with the Boston multiplier.
_CITY_MULTIPLIERS: dict[str, tuple[tuple[str, float], ...]] = {
    "united states": (
        (r"san francisco|bay area|silicon valley|san jose|oakland|palo alto|"
         r"new york|nyc|manhattan|brooklyn|seattle|bellevue", 1.25),
        (r"boston|cambridge|washington,? ?d ?c|arlington|los angeles|"
         r"san diego|denver|austin|san mateo|irvine", 1.12),
    ),
    "australia": (
        (r"sydney|north sydney|parramatta|macquarie park|melbourne", 1.05),
        (r"canberra", 1.03),
        (r"adelaide|hobart|launceston|darwin|townsville|cairns|toowoomba|"
         r"ballarat|bendigo|geelong|wollongong", 0.95),
    ),
    "canada": (
        (r"toronto|vancouver|mississauga|burnaby|markham|north york|"
         r"etobicoke|richmond hill|oakville|brampton", 1.10),
        (r"winnipeg|regina|saskatoon|halifax|moncton|fredericton|"
         r"charlottetown|thunder bay|sudbury|st john", 0.92),
    ),
}


#: PAY LEVEL BY STATE AND PROVINCE.
#:
#: LinkedIn writes the region as the two-letter code after the city -- "Detroit,
#: MI", "Montreal, QC" -- and the metro list below knew a dozen big cities and
#: nothing else, so every advert outside them was priced as if it were an
#: average of the whole country. A Detroit help desk and a Mississippi help
#: desk are not the same ask. The metro tiers still win where they hit: San
#: Francisco is not California.
_US_STATE_FACTORS: dict[str, float] = {
    "AK": 1.05, "AL": 0.90, "AR": 0.88, "AZ": 0.98, "CA": 1.18, "CO": 1.08,
    "CT": 1.06, "DC": 1.15, "DE": 1.00, "FL": 0.97, "GA": 0.98, "HI": 1.08,
    "IA": 0.93, "ID": 0.94, "IL": 1.02, "IN": 0.93, "KS": 0.93, "KY": 0.91,
    "LA": 0.91, "MA": 1.14, "MD": 1.08, "ME": 0.95, "MI": 0.95, "MN": 1.00,
    "MO": 0.94, "MS": 0.87, "MT": 0.93, "NC": 0.98, "ND": 0.95, "NE": 0.94,
    "NH": 1.02, "NJ": 1.10, "NM": 0.92, "NV": 0.98, "NY": 1.15, "OH": 0.95,
    "OK": 0.90, "OR": 1.05, "PA": 1.00, "RI": 1.00, "SC": 0.93, "SD": 0.92,
    "TN": 0.95, "TX": 1.00, "UT": 0.98, "VA": 1.06, "VT": 0.97, "WA": 1.15,
    "WI": 0.95, "WV": 0.87, "WY": 0.93,
}
_CA_PROVINCE_FACTORS: dict[str, float] = {
    "AB": 1.02, "BC": 1.05, "MB": 0.92, "NB": 0.90, "NL": 0.92, "NS": 0.92,
    "NT": 1.05, "NU": 1.05, "ON": 1.05, "PE": 0.88, "QC": 0.97, "SK": 0.93,
    "YT": 1.00,
}
#: The same regions spelled out, for adverts that never print the code
#: ("Michigan, United States", "Ontario, Canada").
_REGION_NAMES: dict[str, str] = {
    "alaska": "AK", "alabama": "AL", "arkansas": "AR", "arizona": "AZ",
    "california": "CA", "colorado": "CO", "connecticut": "CT",
    "district of columbia": "DC", "washington dc": "DC", "delaware": "DE",
    "florida": "FL", "georgia": "GA", "hawaii": "HI", "iowa": "IA",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "massachusetts": "MA",
    "maryland": "MD", "maine": "ME", "michigan": "MI", "minnesota": "MN",
    "missouri": "MO", "mississippi": "MS", "montana": "MT",
    "north carolina": "NC", "north dakota": "ND", "nebraska": "NE",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM",
    "nevada": "NV", "new york state": "NY", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN",
    "texas": "TX", "utah": "UT", "virginia": "VA", "vermont": "VT",
    "washington": "WA", "wisconsin": "WI", "west virginia": "WV",
    "wyoming": "WY",
    "alberta": "AB", "british columbia": "BC", "manitoba": "MB",
    "new brunswick": "NB", "newfoundland": "NL", "labrador": "NL",
    "nova scotia": "NS", "northwest territories": "NT", "nunavut": "NU",
    "ontario": "ON", "prince edward island": "PE", "quebec": "QC",
    "saskatchewan": "SK", "yukon": "YT",
}


def region_code_of(location: str) -> str:
    """The US state / Canadian province an advert names, as its code, or "".

    The code is read from the RAW text (a casefolded "on"/"in" is a word, not
    a province); only when there is none does the spelled-out name decide.
    """
    for code in re.findall(r",\s*([A-Z]{2})(?![A-Za-z])", str(location or "")):
        if code in _CA_PROVINCE_CODES or code in _US_STATE_CODES:
            return code
    probe = _normalize(location)
    if not probe:
        return ""
    best = ""
    for name, code in _REGION_NAMES.items():
        if re.search(rf"(?:^|\s){re.escape(name)}(?:$|\s|,)", probe) and len(name) > len(best):
            best = name
    return _REGION_NAMES.get(best, "")


def region_factor(country: str, location: str) -> float:
    """Pay level of the advert's state/province, 1.0 when it names none."""
    code = region_code_of(location)
    if not code:
        return 1.0
    table = _CA_PROVINCE_FACTORS if country == "canada" else _US_STATE_FACTORS
    return float(table.get(code, 1.0))


def role_of(title: str) -> str:
    """The pay-table role behind an advert title, or "" when unrecognised."""
    probe = _normalize(title)
    if not probe:
        return ""
    for role, pattern in _ROLE_PATTERNS:
        if re.search(pattern, probe, re.I):
            return role
    return ""


def level_of(title: str) -> str:
    """"junior" only when the advert says so; otherwise the applicant's own."""
    return "junior" if _JUNIOR_TITLE_RE.search(str(title or "")) else "mid"


def _city_multiplier(country: str, location: str) -> float:
    probe = _normalize(location)
    tiers = _CITY_MULTIPLIERS.get(country, ())
    if not probe or not tiers:
        return 1.0
    for pattern, factor in tiers:
        if re.search(pattern, probe, re.I):
            return factor
    # No metro of its own: the state/province is what the advert is saying.
    return region_factor(country, location)


#: Belgium's Blue Card minimum is regional (2026): Brussels 56,976 (the
#: national figure), Flanders 63,586, Wallonia 55,052 under three years of
#: experience.
_REGIONAL_FLOORS: dict[str, tuple[tuple[str, int], ...]] = {
    "belgium": (
        (r"antwerp|antwerpen|ghent|gent|leuven|mechelen|bruges|brugge|kortrijk|hasselt|genk|aalst"
         r"|sint|flanders|flemish|vlaanderen|vlaams|zaventem|diegem|machelen|vilvoorde|lier|ostend|oostende|roeselare|herentals|turnhout|geel", 64_000),
        (r"liege|liège|namur|charleroi|mons|wallonia|walloon|wallonie|louvain-la-neuve|wavre|nivelles|tournai|mont-saint-guibert|gosselies", 55_500),
    ),
}


@functools.lru_cache(maxsize=1)
def _own_figures() -> dict[str, tuple[int, str]]:
    """The pay the applicant set for themselves, per country.

    ``salary_policy.by_country`` in my_settings.json, e.g.
    ``{"germany": 60000}`` or ``{"poland": {"annual": 180000, "currency":
    "PLN"}}``, and ``salary_policy.home`` for the country they live in. Such a
    figure replaces the table, the role and the region.
    """
    from app import applicant, settings

    try:
        policy = dict(settings.load(settings.ROOT / "external_config.json").get("salary_policy") or {})
    except OSError:
        return {}
    said = {str(k): v for k, v in dict(policy.get("by_country") or {}).items()}
    if applicant.home() and policy.get("home"):
        said.setdefault(applicant.home().key, policy["home"])
    out: dict[str, tuple[int, str]] = {}
    for name, value in said.items():
        key = applicant.country(name).key or name.casefold()
        row = value if isinstance(value, dict) else {"annual": value}
        annual = int(row.get("annual") or int(row.get("monthly") or 0) * 12 or 0)
        currency = str(row.get("currency") or COUNTRY_ANNUAL_SALARY.get(key, DEFAULT_ANNUAL_SALARY)[1]).upper()
        if annual > 0:
            out[key] = (annual, currency)
    return out


def annual_for(
    country: str,
    *,
    role: str = "",
    location: str = "",
) -> tuple[int, str]:
    """(annual gross, currency) for a table key, falling back to the default.

    ``role`` is the advert TITLE, not a table key - the caller has the title,
    and the classification belongs here where both engines inherit it. On
    Canada and the United States the role, its level and the metro decide the
    figure; every other country keeps its single national number.
    """
    own = _own_figures().get(country)
    if own:
        return own
    flat = COUNTRY_ANNUAL_SALARY.get(country, DEFAULT_ANNUAL_SALARY)
    # A permit whose minimum depends on the region (Belgium).
    for pattern, amount in _REGIONAL_FLOORS.get(country, ()):
        if re.search(pattern, _normalize(location), re.I):
            flat = (amount, flat[1])
            break
    table = ROLE_ANNUAL_SALARY.get(country)
    if not table:
        return flat
    key = role_of(role)
    if key not in table:
        return flat
    junior, mid = table[key]
    base = junior if level_of(role) == "junior" else mid
    scaled = base * _city_multiplier(country, location)
    return max(1_000, int(round(scaled / 500.0) * 500)), flat[1]


# ---------------------------------------------------------------------------
# The advert's own published band
# ---------------------------------------------------------------------------
#
# Pay-transparency laws keep raising the share of adverts that publish a range
# (36 of the 146 captured here did, most of them North American; EU adverts
# follow from 2026). Once the employer has named the range, the policy figure
# is no longer the answer: the applicant's standing rule is to ask for the
# FLOOR of the posted band -- the lowest figure the employer already accepts.
_NUMBER = (
    r"(?:\d{1,3}(?:[,.'’   ]\d{3})+|\d{2,7})(?:[.,]\d{1,2})?"
    r"(?:\s?[kK](?![a-zA-Z]))?"
)
_BAND_SEP = r"\s*(?:-|–|—|to|bis|do|a)\s*"
_BAND_PERIODS = {
    "hourly": (
        r"/\s?h(?:r|our)?\b|per\s+hour|an\s+hour|hourly|/\s?std\b|pro\s+stunde|"
        r"stundenlohn|na\s+godzin\w*|/\s?godz\w*"
    ),
    "monthly": (
        r"/\s?(?:mo|mth|month|monat|mies\w*|mc)\b|per\s+month|a\s+month|monthly|"
        r"pro\s+monat|monatlich|miesięcznie|mesicne|měsíčně|"
        r"mensuel\w*|par\s+mois|al\s+mes|mensual\w*|per\s+maand"
    ),
    "daily": r"/\s?(?:day|tag)\b|per\s+day|a\s+day|daily|day\s+rate|pro\s+tag|tagessatz",
    "annual": (
        r"/\s?(?:yr|year|jahr|an)\b|per\s+(?:year|annum)|a\s+year|annual(?:ly)?|yearly|"
        r"p\.\s?a\.?|pro\s+jahr|jährlich|jahresgehalt|par\s+an|al\s+año|"
        r"anual\w*|rocznie|per\s+jaar"
    ),
}
_PERIOD_RE = "|".join(f"(?P<{k}>{v})" for k, v in _BAND_PERIODS.items())
_DOLLAR_TOKENS = {"USD": (r"US\$", r"\$", r"\bUSD\b"), "CAD": (r"C\$", r"CAD\$", r"\$", r"\bCAD\b"),
                  "AUD": (r"A\$", r"AU\$", r"AUD\$", r"\$", r"\bAUD\b")}
# Local names too short or too common to stand for money on their own ("try",
# "lei", "ft", "zl") are left out; the ISO code still tags the band.
_WORD_MARKER_MIN = 4


def _money_tokens(currency: str) -> tuple[str, ...]:
    if currency in _DOLLAR_TOKENS:
        return _DOLLAR_TOKENS[currency]
    tokens = [rf"\b{currency}\b"]
    for marker in _CURRENCY_MARKERS.get(currency, ()):
        if any(ch in marker for ch in "€$£łčć"):
            tokens.append(re.escape(marker))
        elif len(marker) >= _WORD_MARKER_MIN and " " not in marker:
            tokens.append(rf"\b{re.escape(marker)}\b")
    return tuple(tokens)


#: Currency codes that are everyday words unless written in capitals.
_WORD_NOT_MONEY = re.compile(r"(?i:all)|[Mm]ad|[Tt]op|[Cc]up|[Gg]el|[Rr]on|[Tt]ry|[Ss]os|[Bb]am")


def _foreign_money_re(currency: str) -> re.Pattern[str]:
    own = set(_money_tokens(currency))
    foreign: list[str] = [r"₺"]
    for code in set(EUR_RATES) | set(_CURRENCY_MARKERS):
        if code == currency or code == "TRY":
            continue
        foreign.extend(t for t in _money_tokens(code) if t not in own)
    return re.compile("|".join(dict.fromkeys(foreign)), re.I)


def _band_re(currency: str) -> re.Pattern[str]:
    tok = "(?:" + "|".join(_money_tokens(currency)) + ")"
    return re.compile(
        rf"(?P<s1>{tok})?\s?(?P<low>{_NUMBER})\s?(?P<s2>{tok})?"
        rf"{_BAND_SEP}"
        rf"(?P<s3>{tok})?\s?(?P<high>{_NUMBER})\s?(?P<s4>{tok})?"
        rf"(?:\s*(?:gross|brutto|net|netto|base|\(.{{0,12}}\)))?"
        rf"\s*(?:{_PERIOD_RE})?",
        re.I,
    )


def _band_number(raw: str) -> float | None:
    text = raw.strip()
    thousands = text[-1:] in "kK"
    text = text.rstrip("kK").strip()
    if re.fullmatch(r"\d{1,3}(?:[,.'’   ]\d{3})+", text):
        value = float(re.sub(r"\D", "", text))
    else:
        try:
            value = float(text.replace(",", "."))
        except ValueError:
            return None
    return value * 1000 if thousands else value


def _to_period(amount: float, source: str, target: str) -> float:
    per_year = {"hourly": FULL_TIME_HOURS_PER_YEAR, "monthly": 12, "annual": 1}
    return amount * per_year[source] / per_year[target]


#: Cents after a grouped or a five-digit amount, in both writing styles.
_CENTS = re.compile(
    r"(?<![\d.,])(?:(\d{1,3}(?:,\d{3})+)\.\d{2}|(\d{1,3}(?:\.\d{3})+),\d{2}|(\d{5,7})[.,]\d{2})(?![\d])")


def published_band(
    text: str,
    currency: str,
    period: str,
) -> tuple[int, int] | None:
    """(low, high) the advert itself names, in ``period``, or None.

    The band must be in ``currency``: tagged with its symbol or code, or --
    for CAD/USD only, where the page's bare "$" is unambiguous -- untagged. A
    band written in another currency is left alone; converting someone else's
    posted range is guesswork the applicant cannot defend. A band posted per
    hour/month/year is carried to the asked period (hourly = annual/2080); a
    day rate is never carried.
    """
    currency = (currency or "").upper()
    if period not in {"hourly", "monthly", "annual"} or currency not in EUR_RATES:
        return None
    rate = EUR_RATES[currency]
    # Cents hide the whole band: "$74,800.00 - $130,900.00" was never read and
    # the answer went out at 40,000 - 60,000 (2026-12-26). Hourly "35.50" stays.
    body = _CENTS.sub(lambda m: m.group(1) or m.group(2) or m.group(3), str(text or "")[:20_000])
    body = re.sub(r"\b(USD|CAD|AUD|NZD|SGD)\s*\$\s*(?=\d)", r"\1 ", body)  # "USD $71,150 - USD $113,850"
    foreign = _foreign_money_re(currency)
    for match in _band_re(currency).finditer(body):
        tagged = any(match.group(g) for g in ("s1", "s2", "s3", "s4"))
        if not tagged and currency not in _DOLLAR_TOKENS:
            continue
        window = body[max(0, match.start() - 24):match.end() + 24]
        # "$86,600 - $181,800 / All offers are contingent...": ALL is the Albanian
        # lek, and the band was dropped for it (2026-12-26).
        if any(not _WORD_NOT_MONEY.fullmatch(m.group(0)) for m in foreign.finditer(window)):
            continue
        low_raw, high_raw = match.group("low"), match.group("high")
        low, high = _band_number(low_raw), _band_number(high_raw)
        if low is None or high is None:
            continue
        # "120-150k": the suffix on the top figure covers the floor too.
        if high_raw.strip()[-1:] in "kK" and low < 1000 <= high:
            low *= 1000
        if high < low or low <= 0:
            continue
        if match.group("daily"):
            continue
        if not tagged and not any(match.group(k) for k in ("hourly", "monthly", "annual"))                 and low < 10_000:
            continue
        band_period = next(
            (k for k in ("hourly", "monthly", "annual") if match.group(k)), ""
        )
        # THE PERIOD MAY CLOSE THE SENTENCE. Sezzle: "$12,500 - $20,800 USD
        # based on location and experience level per month" -- read as a
        # year, the floor 12,500 went into a YEARLY box (150,000 meant).
        if not band_period:
            # A tag boundary is a line break in page text ("...level</strong>
            # per month"); only a sentence end or blank line closes it.
            tail = re.split(r"\.(?:\s|$)|\n\s*\n", body[match.end():match.end() + 160], maxsplit=1)[0]
            later = re.search(_PERIOD_RE, tail, re.I)
            if later:
                if later.groupdict().get("daily"):
                    continue
                band_period = next(
                    (k for k in ("hourly", "monthly", "annual") if later.groupdict().get(k)), ""
                )
        high_eur = high / rate
        if not band_period:
            if high_eur < 500:
                band_period = "hourly"
            elif currency not in _DOLLAR_TOKENS and high_eur <= 15_000:
                band_period = "monthly"
            else:
                band_period = "annual"
        low_eur = low / rate
        sane = {
            "hourly": 7 <= low_eur and high_eur <= 400,
            "monthly": 500 <= low_eur and high_eur <= 40_000,
            "annual": 7_000 <= low_eur and high_eur <= 1_000_000,
        }[band_period]
        if not sane:
            continue
        low = _to_period(low, band_period, period)
        high = _to_period(high, band_period, period)
        return int(round(low)), int(round(high))
    return None




def monthly_from_annual(annual: int, currency: str) -> int:
    """A twelfth of the annual figure, rounded the way that currency is quoted."""
    if currency in _COARSE_MONTHLY:
        step = 5_000
    elif currency in _MEDIUM_MONTHLY:
        step = 100
    else:
        step = 50
    return max(step, int(math.ceil((annual / 12) / step) * step))


#: Hours in a full-time working year, 40 x 52. The US/Canada convention, and
#: the divisor the external engine was already using before both engines read
#: this table.
FULL_TIME_HOURS_PER_YEAR = 2080


def hourly_from_annual(annual: int, currency: str) -> int:
    """The hourly rate behind an annual figure.

    American and Canadian adverts quote hourly far more often than European
    ones do, and both engines used to decline an hourly question outright --
    which on those two markets means stopping the run and asking the applicant
    for a number the policy already fixes.
    """
    step = 5 if currency in _COARSE_MONTHLY else 1
    return max(step, int(math.ceil((annual / FULL_TIME_HOURS_PER_YEAR) / step) * step))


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
    "CAD": 1.47,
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
    "AUD": 1.66,
    "NZD": 1.82,
    "AED": 3.97,     # pegged to USD (3.6725)
}

#: Symbols and local names that identify a currency inside a question label.
#: Longest match wins, so "zl" cannot shadow "zloty".
_CURRENCY_MARKERS: dict[str, tuple[str, ...]] = {
    "EUR": ("eur", "euro", "euros", "€"),
    "USD": ("usd", "us dollar", "us dollars", "us$", "dollar", "dollars", "$"),
    "CAD": ("cad", "canadian dollar", "canadian dollars", "c$", "cad$"),
    "AUD": ("aud", "australian dollar", "australian dollars", "a$", "au$", "aud$"),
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
    "AED": ("aed", "dirham", "dirhams", "dhs"),
}


#: Currencies outside Europe that a role may still quote in. They carry no
#: rate on purpose for the rarer ones: the point is that the question is
#: RECOGNISED as naming a currency, so an unconvertible one makes the caller
#: decline instead of typing a European figure into it. Found by a Tokyo role
#: asking "(in JPY)" and receiving 2900 -- the default EUR monthly figure,
#: worth about 18 EUR once read as yen.
_EXTRA_CODES: frozenset[str] = frozenset({
    "JPY", "AUD", "NZD", "CNY", "HKD", "SGD", "KRW", "INR", "IDR",
    "MYR", "THB", "PHP", "VND", "TWD", "PKR", "BDT", "LKR", "NPR",
    "RUB", "KZT", "UZS", "AED", "SAR", "QAR", "KWD", "BHD", "OMR", "JOD",
    "ILS", "EGP", "MAD", "TND", "DZD", "NGN", "KES", "GHS", "ZAR", "ETB",
    "BRL", "MXN", "ARS", "CLP", "COP", "PEN", "UYU", "CRC", "DOP",
})


#: Markers that name a dollar without saying whose. In Toronto "$" means CAD
#: and in Austin it means USD, so the role's own currency decides -- otherwise
#: a Canadian question converts CAD to USD and understates the ask by a third.
#: "us$", "usd", "cad" and "canadian dollar" are explicit and never ambiguous.
_AMBIGUOUS_DOLLAR_MARKERS: frozenset[str] = frozenset({"$", "dollar", "dollars"})

#: Currencies a bare dollar sign can legitimately mean.
_DOLLAR_CURRENCIES: frozenset[str] = frozenset({
    "USD", "CAD", "AUD", "NZD", "SGD", "HKD",
})


#: ISO codes that are also ordinary words ("try", "all", "top", "mad"...).
_WORDLIKE_CODES = frozenset({"try", "all", "cop", "mad", "top", "bob", "pen", "gel", "dop", "sos", "bam", "lei", "cup", "kes", "mur"})


def currency_in_question(text: str, *, local_currency: str = "") -> str:
    """The currency a question explicitly asks for, or "" when it names none.

    Only an explicit mention counts. A bare "expected salary" field must stay
    unconverted so the country's own denomination is used, which is what makes
    a numeric-only ATS input executable in the first place.

    ``local_currency`` is the role country's own currency. It settles the one
    marker that cannot settle itself: a bare "$" on a Canadian form means CAD,
    not USD.
    """
    probe = _normalize(text)
    raw = str(text or "").casefold()
    best_code, best_marker = "", ""
    # EXAMPLES ARE NOT A REQUEST. AIG (Charlotte): "Include relevant currency
    # (e.g. USD, EUR. JPY)" turned the dollar figure into 73,000 EUR (2026-12-27).
    listed = {t for t in re.findall(r"\b[A-Z]{3}\b", str(text or "")) if t in _CURRENCY_MARKERS or t in EUR_RATES}
    if len(listed) >= 2 and ((local_currency or "").upper() in listed or re.search(
        r"(?i)\be\.?\s?g\b|\bfor example\b|\bsuch as\b|\bz\.\s?b\.|\betc\b|\b(?:relevant|local|which|specify|include|state|indicate)\b.{0,20}\bcurrency\b", str(text or ""))):
        return ""
    for code, markers in _CURRENCY_MARKERS.items():
        for marker in markers:
            # A marker carrying a symbol survives no normalisation, so it is
            # matched against the raw text. "c$" must be one of these, or the
            # stripped probe never contains its dollar sign at all.
            if any(ch in marker for ch in "€$£łčć"):
                hit = marker in raw
            else:
                hit = re.search(rf"(?:^|\s){re.escape(marker)}(?:$|\s)", probe) is not None
                # A CODE THAT IS ALSO A WORD COUNTS ONLY AS A CODE. "Please
                # try to ..." beside Cantor Fitzgerald's (New York) salary box
                # read as Turkish lira: 2,750,000 TRY went to a US employer.
                if hit and marker in _WORDLIKE_CODES and not re.search(
                    rf"(?<![A-Za-z]){re.escape(marker.upper())}(?![A-Za-z])", str(text or "")
                ):
                    hit = False
            if hit and len(marker) > len(best_marker):
                best_code, best_marker = code, marker
    if best_code:
        if best_marker in _AMBIGUOUS_DOLLAR_MARKERS:
            local = (local_currency or "").upper()
            if local in _DOLLAR_CURRENCIES:
                return local
        return best_code

    # No named marker matched. Fall back to a bare ISO code, checked against a
    # known list so an ordinary three-letter word cannot be mistaken for one.
    for token in re.findall(r"\b[A-Za-z]{3}\b", str(text or "")):
        code = token.upper()
        # A bare code is written in capitals; "try", "all", "top" are words.
        if token != code and code.casefold() in _WORDLIKE_CODES:
            continue
        # "All fields are required" is not Albanian lek. A broad ATS helper
        # context otherwise converts Germany's 44,000 EUR into 4,400,000 ALL.
        if code == "ALL" and not re.search(
            r"(?:\b(?:in|currency|währung|wahrung)\s*[:(]?\s*ALL\b|\d\s*ALL\b|\(ALL\))",
            str(text or ""),
        ):
            continue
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


_MULTI_SITE_RE = re.compile(
    r"\b(remote|fully remote|multiple locations|locations|hybrid remote)\b"
)


#: Words of a company description, not of a hiring line.
_COMPANY_PROFILE_RE = re.compile(
    r"\b(headquarter\w*|employees|offices?|presence|subsidiar\w*|founded|"
    r"group|sites in|countries)\b"
)


def advert_pay_country(location: str, page_text: str, *, role: str = "") -> str:
    """The best-paid country a multi-country remote advert lists, else "".

    Simple Life's "IT Systems Engineer" reached the queue as "Romania
    (On-site)"; its own page says "Locations Poland, Armenia, Cyprus, Georgia,
    Kazakhstan, Portugal, Romania, Serbia - Fully Remote" with the office in
    Cyprus. The Romania figure went out (21932 EUR), the cheapest of the eight.
    When the employer hires from several countries the applicant is one of
    those hires, so the ask is the highest of them, compared in EUR.
    """
    # THE HIRING LINE, NOT THE COMPANY PROFILE. MDS (Lisboa/Porto) said "an
    # active presence in 11 countries - Portugal, Brazil, Spain, ...
    # Switzerland" under "Who we are"; read page-wide it asked 82000 EUR, a
    # Swiss figure, for a Portuguese role. Beyond Gravity (Lisbon) did the
    # same through "headquartered in Zurich, Switzerland ... sites in six
    # countries": 78000 EUR for an IT workplace role in Portugal. One short
    # line that itself lists where the hire may sit decides; a sentence about
    # the company never does.
    listed: set[str] = set()
    for line in str(page_text or "").splitlines():
        probe = _normalize(line)
        if not probe or len(probe) > 300 or not _MULTI_SITE_RE.search(probe):
            continue
        if _COMPANY_PROFILE_RE.search(probe):
            continue
        found = {
            canonical
            for canonical in COUNTRY_ALIASES
            if canonical in COUNTRY_ANNUAL_SALARY
            and re.search(rf"(?:^|\s){re.escape(_normalize(canonical))}(?:$|\s)", probe)
        }
        if len(found) > len(listed):
            listed = found
    home = country_of(location)
    # THE APPLICANT'S OWN SEARCH LOCATION DECIDES (user, 2026-10-15). Power
    # Digital's "Spain (Remote)" lists twelve hiring countries; the richest,
    # Canada, priced the Spanish role at 80000. A known home country is the
    # salary country; the best-paid listed one only stands in when none is.
    if home or len(listed) < 2:
        return ""

    def in_eur(country: str) -> int:
        annual, currency = annual_for(country, role=role, location=location)
        return convert(annual, currency, "EUR") or 0

    best = max(sorted(listed), key=in_eur)
    return best if best != home else ""


def round_for_period(amount: int, currency: str, period: str) -> int:
    """Round a converted figure the way that currency is normally quoted."""
    if period == "hourly":
        step = 5 if currency in _COARSE_MONTHLY else 1
    elif period == "monthly":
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
    # UP, never down: the figure is a permit minimum. NewCold (NL) was told
    # 4,400/month when 53,000/12 is 4,417 (2026-12-21).
    return max(step, int(math.ceil(amount / step) * step))
