from __future__ import annotations

"""TZID resolution for calendar invites, without a new dependency.

``zoneinfo`` ships in the stdlib but the IANA database does not ship with
Windows, so ``ZoneInfo("Europe/Amsterdam")`` raises ZoneInfoNotFoundError on
this machine unless the ``tzdata`` wheel is installed.  A meeting invite is
exactly the payload where dropping the zone is unacceptable: an invite at
14:00 Amsterdam read as 14:00 Istanbul is an hour late, and one read as naive
local time silently changes whether "did I already miss it" is true.

So: try ``zoneinfo`` first -- it is authoritative and it starts working the
moment ``tzdata`` is present -- and otherwise fall back to the two DST rules
that cover every zone a European or US recruiter actually schedules in.  The
fallback is a rule, not a table of dates, so it does not expire.
"""

from datetime import datetime, timedelta, timezone

try:  # pragma: no cover - depends on whether tzdata is installed
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[misc,assignment]


#: zone -> (standard offset hours, dst rule).  ``eu`` and ``us`` are the two
#: rules; ``None`` means the zone does not observe DST.
_ZONES: dict[str, tuple[float, str | None]] = {
    "utc": (0, None),
    "etc/utc": (0, None),
    "gmt": (0, None),
    "europe/london": (0, "eu"),
    "europe/dublin": (0, "eu"),
    "europe/lisbon": (0, "eu"),
    "europe/amsterdam": (1, "eu"),
    "europe/brussels": (1, "eu"),
    "europe/berlin": (1, "eu"),
    "europe/paris": (1, "eu"),
    "europe/madrid": (1, "eu"),
    "europe/rome": (1, "eu"),
    "europe/vienna": (1, "eu"),
    "europe/zurich": (1, "eu"),
    "europe/prague": (1, "eu"),
    "europe/warsaw": (1, "eu"),
    "europe/budapest": (1, "eu"),
    "europe/stockholm": (1, "eu"),
    "europe/oslo": (1, "eu"),
    "europe/copenhagen": (1, "eu"),
    "europe/helsinki": (2, "eu"),
    "europe/athens": (2, "eu"),
    "europe/bucharest": (2, "eu"),
    "europe/tallinn": (2, "eu"),
    "europe/riga": (2, "eu"),
    "europe/vilnius": (2, "eu"),
    "europe/kiev": (2, "eu"),
    "europe/istanbul": (3, None),      # permanent +03 since 2016
    "asia/istanbul": (3, None),
    "europe/moscow": (3, None),
    "america/new_york": (-5, "us"),
    "america/toronto": (-5, "us"),
    "america/chicago": (-6, "us"),
    "america/denver": (-7, "us"),
    "america/los_angeles": (-8, "us"),
    "asia/dubai": (4, None),
    "asia/jerusalem": (2, "eu"),
    "asia/kolkata": (5.5, None),
    "asia/singapore": (8, None),
    "australia/sydney": (10, None),    # southern DST omitted on purpose
}

#: Zone names Outlook writes instead of IANA ids.
_WINDOWS_ALIASES: dict[str, str] = {
    "w. europe standard time": "europe/berlin",
    "central europe standard time": "europe/budapest",
    "central european standard time": "europe/warsaw",
    "romance standard time": "europe/paris",
    "gmt standard time": "europe/london",
    "greenwich standard time": "utc",
    "utc": "utc",
    "turkey standard time": "europe/istanbul",
    "e. europe standard time": "europe/bucharest",
    "fle standard time": "europe/helsinki",
    "gtb standard time": "europe/athens",
    "eastern standard time": "america/new_york",
    "central standard time": "america/chicago",
    "mountain standard time": "america/denver",
    "pacific standard time": "america/los_angeles",
    "india standard time": "asia/kolkata",
}


def _last_sunday(year: int, month: int) -> datetime:
    day = 31 if month in (1, 3, 5, 7, 8, 10, 12) else 30
    probe = datetime(year, month, day)
    return probe - timedelta(days=(probe.weekday() + 1) % 7)


def _nth_sunday(year: int, month: int, nth: int) -> datetime:
    probe = datetime(year, month, 1)
    probe += timedelta(days=(6 - probe.weekday()) % 7)
    return probe + timedelta(weeks=nth - 1)


def _in_dst(moment: datetime, rule: str, std_hours: float) -> bool:
    """``moment`` is the local wall clock time in the zone."""
    year = moment.year
    if rule == "eu":
        # EU switches at 01:00 UTC, i.e. at 01:00 + std offset local.
        start = _last_sunday(year, 3) + timedelta(hours=1 + std_hours)
        end = _last_sunday(year, 10) + timedelta(hours=1 + std_hours + 1)
        return start <= moment < end
    if rule == "us":
        # US switches at 02:00 local standard time.
        start = _nth_sunday(year, 3, 2) + timedelta(hours=2)
        end = _nth_sunday(year, 11, 1) + timedelta(hours=2)
        return start <= moment < end
    return False


def normalize_zone(name: str) -> str:
    key = str(name or "").strip().strip('"').casefold().replace(" ", "_")
    if not key:
        return ""
    windows = _WINDOWS_ALIASES.get(str(name or "").strip().strip('"').casefold())
    if windows:
        return windows
    return key


def resolve(naive: datetime, tzid: str) -> datetime:
    """Attach a timezone to a wall-clock ``naive`` datetime read from an ICS.

    Returns an aware datetime.  When the zone cannot be identified at all the
    input is returned unchanged (still naive) -- the caller treats a naive
    value as local time and the report prints the zone name verbatim, which is
    honest, where a guessed offset would not be.
    """
    if naive is None or naive.tzinfo is not None:
        return naive
    key = normalize_zone(tzid)
    if not key:
        return naive
    if ZoneInfo is not None:
        try:
            return naive.replace(tzinfo=ZoneInfo(key.replace("_", "/") if "/" in key else key))
        except Exception:
            pass
        try:
            return naive.replace(tzinfo=ZoneInfo(tzid))
        except Exception:
            pass
    entry = _ZONES.get(key)
    if entry is None:
        return naive
    std_hours, rule = entry
    offset = std_hours + (1 if rule and _in_dst(naive, rule, std_hours) else 0)
    return naive.replace(tzinfo=timezone(timedelta(hours=offset)))


def local_now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


def to_local(moment: datetime | None) -> datetime | None:
    """Aware -> local; naive is assumed to already be local wall clock."""
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(local_now().tzinfo)
