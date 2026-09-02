from __future__ import annotations

"""Minimal iCalendar reader for the parts that decide urgency.

A full RFC 5545 parser is not needed and would be a liability: this reads the
five properties that answer "when is it, what is it, and is it still on" and
ignores everything else, including recurrence.  A RRULE invite is reported at
its DTSTART, which is the occurrence the mail was actually about.
"""

import re
from datetime import datetime

from .models import CalendarEvent
from .timezones import resolve

_UNFOLD = re.compile(r"\r?\n[ \t]")
_DATE_UTC = re.compile(r"^(\d{8})T(\d{6})Z$")
_DATE_LOCAL = re.compile(r"^(\d{8})T(\d{6})$")
_DATE_ONLY = re.compile(r"^(\d{8})$")


#: RFC 5545 text escapes, longest first so the backslash rule runs last.
_TEXT_ESCAPES = (
    ("\\n", "\n"),
    ("\\N", "\n"),
    ("\\,", ","),
    ("\\;", ";"),
    ("\\\\", "\\"),
)


def _unescape(value: str) -> str:
    out = value
    for token, replacement in _TEXT_ESCAPES:
        out = out.replace(token, replacement)
    return out.strip()


def _parse_value(value: str, params: dict[str, str]) -> tuple[datetime | None, bool]:
    raw = value.strip()
    match = _DATE_UTC.match(raw)
    if match:
        stamp = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
        from datetime import timezone as _tz

        return stamp.replace(tzinfo=_tz.utc), False
    match = _DATE_LOCAL.match(raw)
    if match:
        stamp = datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H%M%S")
        tzid = params.get("TZID", "")
        return (resolve(stamp, tzid) if tzid else stamp), False
    match = _DATE_ONLY.match(raw)
    if match:
        return datetime.strptime(raw, "%Y%m%d"), True
    return None, False


def parse(text: str) -> list[CalendarEvent]:
    """Return every VEVENT in an iCalendar document."""
    if not text or "BEGIN:VEVENT" not in text.upper():
        return []
    body = _UNFOLD.sub("", text)
    method = ""
    events: list[CalendarEvent] = []
    current: CalendarEvent | None = None

    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("BEGIN:VEVENT"):
            current = CalendarEvent()
            continue
        if upper.startswith("END:VEVENT"):
            if current is not None:
                current.method = method
                events.append(current)
            current = None
            continue
        name, sep, value = line.partition(":")
        if not sep:
            continue
        parts = name.split(";")
        prop = parts[0].strip().upper()
        params: dict[str, str] = {}
        for chunk in parts[1:]:
            key, _, val = chunk.partition("=")
            params[key.strip().upper()] = val.strip().strip('"')

        if prop == "METHOD":
            method = value.strip().upper()
            continue
        if current is None:
            continue
        if prop == "SUMMARY":
            current.summary = _unescape(value)
        elif prop == "LOCATION":
            current.location = _unescape(value)
        elif prop == "URL":
            current.url = value.strip()
        elif prop == "ORGANIZER":
            current.organizer = value.strip().replace("mailto:", "").replace("MAILTO:", "")
        elif prop == "DTSTART":
            current.start, current.all_day = _parse_value(value, params)
        elif prop == "DTEND":
            current.end, _ = _parse_value(value, params)
        elif prop == "STATUS" and value.strip().upper() == "CANCELLED":
            current.method = current.method or "CANCEL"
        elif prop == "DESCRIPTION" and not current.url:
            found = re.search(r"https?://[^\s<>\"]+", _unescape(value))
            if found:
                current.url = found.group(0)

    if method:
        for event in events:
            if not event.method or event.method == "CANCEL":
                event.method = event.method or method
    return events
