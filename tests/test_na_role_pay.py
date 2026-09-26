"""Canada and the United States: role pay, country reading, posted bands.

Written after the live check: real LinkedIn cards for "Jobs in Canada" and
"Jobs in United States" resolved 14/14, and these are the cases that were
wrong on the way there (a Cambridge, ON advert priced with the Boston
multiplier) or that cost money if they ever regress.
"""
import pytest

from app.country_pay import (
    annual_for,
    published_band,
    region_code_country,
    resolve_country,
    role_of,
    level_of,
)


@pytest.mark.parametrize(
    "location, expected",
    [
        ("Montreal, QC (On-site)", "canada"),
        ("Vancouver, BC", "canada"),
        ("Austin, TX", "united states"),
        ("Moncton, NB (Hybrid)", "canada"),
        ("Boise, ID", "united states"),
        # Ordinary words that happen to be region codes stay words.
        ("no, in the office three days", ""),
        ("Remote", ""),
        ("Istanbul, Türkiye", ""),
    ],
)
def test_region_code_is_read_by_shape(location: str, expected: str) -> None:
    assert region_code_country(location) == expected


def test_search_box_settles_a_card_that_names_no_country() -> None:
    # LinkedIn writes "(Remote)" on the card; the search said Canada.
    assert resolve_country("(Remote)", "Canada") == "canada"
    assert resolve_country("Greater Montreal Metropolitan Area") == "canada"
    # A work mode alone never ends the search.
    assert resolve_country("Hybrid", "") == ""


@pytest.mark.parametrize(
    "title, role, level",
    [
        ("Desktop Support Engineer", "help_desk", "mid"),
        ("Junior System Administrator", "sysadmin", "junior"),
        ("IT Support Analyst (L2)", "help_desk", "mid"),
        ("Cloud Security Engineer", "security", "mid"),
        ("Network Operations NOC Technician", "network", "mid"),
        ("IT Infrastructure Engineer", "sysadmin", "mid"),
    ],
)
def test_role_and_level_come_from_the_title(title: str, role: str, level: str) -> None:
    assert role_of(title) == role
    assert level_of(title) == level


def test_metro_layer_is_scoped_to_its_own_country() -> None:
    # Cambridge, ON is not Cambridge, MA: the Ontario advert was being priced
    # with the Boston multiplier. Each now carries its own region factor
    # (ON 1.05 / the Boston metro tier), never the other country's.
    ontario, _ = annual_for("canada", role="IT Support Specialist",
                            location="Cambridge, ON (On-site)")
    massachusetts, _ = annual_for("united states", role="IT Support Specialist",
                                  location="Cambridge, MA")
    assert ontario == 65_000  # 62000 CAD scaled by Ontario, not by Boston
    assert massachusetts > 55_000  # 1.12 Boston tier applied


def test_state_and_province_set_the_level() -> None:
    """LinkedIn writes "Detroit, MI"; the pay table must read that code.

    Every advert outside a named metro used to be priced as one national
    average, so a Detroit help desk and a Mississippi help desk asked for the
    same money.
    """
    detroit, _ = annual_for("united states", role="Help Desk Representative",
                            location="Detroit, MI")
    jackson, _ = annual_for("united states", role="Help Desk Representative",
                            location="Jackson, MS")
    seattle, _ = annual_for("united states", role="Systems Administrator",
                            location="Seattle, WA")
    kansas, _ = annual_for("united states", role="Systems Administrator",
                           location="Wichita, KS")
    winnipeg, _ = annual_for("canada", role="IT Support Specialist",
                             location="Winnipeg, MB")
    toronto, _ = annual_for("canada", role="IT Support Specialist",
                            location="Toronto, ON")
    assert jackson < detroit < seattle
    assert kansas < seattle
    assert winnipeg < toronto
    # A spelled-out region counts too: "Michigan, United States".
    assert annual_for(
        "united states", role="Help Desk Representative",
        location="Michigan, United States",
    )[0] == detroit


def test_role_beats_the_flat_country_figure() -> None:
    help_desk, currency = annual_for("canada", role="IT Support Specialist",
                                     location="Ottawa, ON")
    devops, _ = annual_for("canada", role="Cloud Engineer", location="Ottawa, ON")
    assert currency == "CAD"
    assert help_desk < devops


def test_europe_keeps_its_single_national_figure() -> None:
    from app.country_pay import COUNTRY_ANNUAL_SALARY

    for country in ("germany", "poland", "turkiye"):
        assert annual_for(country, role="Cloud Engineer", location="Berlin") == \
            COUNTRY_ANNUAL_SALARY[country]


@pytest.mark.parametrize(
    "text, period, expected",
    [
        ("Compensation: $25 - $30/hr depending on experience", "hourly", (25, 30)),
        ("The range for this role is $75,000 to $90,000 per year.", "annual", (75_000, 90_000)),
        # A band in someone else's currency is not converted.
        ("Salary: €45,000 - €55,000", "annual", None),
        # An hourly band is carried to the asked period (x2080).
        ("$40-$44/hour", "annual", (83_200, 91_520)),
        # Years of experience are not pay.
        ("10 to 15 years of experience", "hourly", None),
    ],
)
def test_published_band_is_read_for_its_own_period(text, period, expected) -> None:
    assert published_band(text, "CAD", period) == expected


def test_european_band_is_read_in_its_own_currency() -> None:
    assert published_band("Gehalt: 55.000 € - 65.000 € brutto pro Jahr", "EUR", "annual") == (55_000, 65_000)
    assert published_band("15 000 - 20 000 PLN brutto/mies.", "PLN", "monthly") == (15_000, 20_000)
    assert published_band("£40,000 - £50,000", "EUR", "annual") is None
