"""Deterministic availability answers. None declines an answer; UNHANDLED delegates to the next policy."""
from __future__ import annotations

import re

from .option_matching import (
    _availability_date,
    _fact,
)
from .semantic_base import (
    _norm_kind,
    normalize_text,
)
from .policy_support import UNHANDLED


_MONTH_STEMS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def _earliest_period(options) -> str | None:
    """The first offered start when every row names a year."""
    import re

    ranked = []
    for option in options or []:
        text = normalize_text(str(option))
        year = re.search(r"\b(20\d{2})\b", text)
        if not year:
            return None
        month = 13
        for word in text.split():
            for i, stem in enumerate(_MONTH_STEMS):
                if word.startswith(stem):
                    month = min(month, i + 1)
        if month == 13:
            quarter = re.search(r"\b(?:q([1-4])|h([12]))\b", text)
            if quarter:
                month = (int(quarter.group(1)) - 1) * 3 + 1 if quarter.group(1) else (int(quarter.group(2)) - 1) * 6 + 1
            elif re.search(r"\b(early|beginning|start|spring)\b", text):
                month = 1
            elif re.search(r"\b(mid|middle|summer)\b", text):
                month = 6
            elif re.search(r"\b(late|end|autumn|fall|winter)\b", text):
                month = 9
            else:
                month = 1
        ranked.append(((int(year.group(1)), month), str(option)))
    if len(ranked) < 2:
        return None
    return min(ranked)[1]


def resolve(
    intent, *, options, facts, applicant, job, required, question, kind,
    residence, citizenship,
):
    if intent == "SIGNATURE_DATE":
        # The day the applicant signs is today. Never a profile date, and never
        # a model's guess at one.
        from datetime import date as _today_date
        import re as _re

        today = _today_date.today()
        # A split date box takes only its own part (Workday CC-305:
        # "Signature Date (Month)" / "(Day)" / "(Year)").
        part = _re.search(r"\((month|day|year)\)\s*$", str(question or ""), _re.I)
        if part:
            value = {"month": f"{today.month:02d}", "day": f"{today.day:02d}", "year": str(today.year)}[part.group(1).lower()]
            return {
                "status": "planned", "intent": intent, "action": "fill_text",
                "value": value, "confidence": 0.99,
                "grounding_keys": [], "short_reason": "a signature is dated today (one part)",
            }
        # The US form (CC-305) is dated MM/DD/YYYY: Sentar's ClearCompany
        # refused "2026-11-24" ("Signature date is required in MM/DD/YYYY
        # format") and a page agent then typed 05/16/2024 (2026-11-24).
        value = today.isoformat()
        hint = str(question or "").casefold()
        try:
            from app.country_pay import country_of as _country_of
            where = _country_of(str((job or {}).get("location") or "")) if isinstance(job, dict) else ""
        except Exception:  # noqa: BLE001
            where = ""
        if _re.search(r"mm\s*/\s*dd\s*/\s*yyyy", hint) or where in {"united states", "usa", "us", "canada"}:
            value = f"{today.month:02d}/{today.day:02d}/{today.year}"
        elif _re.search(r"dd\s*[/.]\s*mm\s*[/.]\s*yyyy", hint):
            value = f"{today.day:02d}/{today.month:02d}/{today.year}"
        # The box's own written format, with its own separator.
        written = _re.search(r"\b(mm|dd)([./-])(mm|dd)\2yyyy\b", hint)
        if written and written.group(1) != written.group(3):
            shown = {"mm": f"{today.month:02d}", "dd": f"{today.day:02d}"}
            value = written.group(2).join((shown[written.group(1)], shown[written.group(3)], str(today.year)))
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": value, "confidence": 0.99,
            "grounding_keys": [], "short_reason": "a signature is dated today",
        }

    if intent == "SIGNATURE_BLOCK":
        # "Signature / Candidate Name / Date" in one box: the applicant's own
        # name twice and today's date.
        from datetime import date as _today_date

        personal = dict(applicant.get("personal") or {})
        name = " ".join(x for x in (
            str(personal.get("first_name") or facts.get("first_name") or "").strip(),
            str(personal.get("last_name") or facts.get("last_name") or "").strip(),
        ) if x) or str(personal.get("full_name") or facts.get("full_name") or "").strip()
        if not name:
            return None
        return {
            "status": "planned", "intent": intent, "action": "fill_text",
            "value": f"Signature: {name}; Candidate Name: {name}; Date: {_today_date.today().isoformat()}",
            "confidence": 0.98, "grounding_keys": ["first_name", "last_name"],
            "short_reason": "signature block signed with the applicant's name and today's date",
        }

    if intent == "START_AVAILABILITY" and options and _norm_kind(kind) == "checkbox_group" \
            and re.search(r"\bshifts?\b|\bschedule\b|\bwhich days\b", normalize_text(question)):
        # "Shift availability (select all that apply)" is every shift: the applicant works
        # any; a model ticked "Evening" alone (Four Seasons, 2026-12-18).
        rows = [str(o) for o in options if not re.search(
            r"(?i)\b(?:none|not available|n/?a|other|part[- ]?time|casual|seasonal|temporary|on[- ]call)\b", str(o))]
        if rows:
            return {"status":"planned","intent":intent,"action":"select_option","value":"||".join(rows),
                    "confidence":0.97,"grounding_keys":["start_availability"],
                    "short_reason":"available for every shift offered"}

    if intent == "START_AVAILABILITY":
        # A DATE CONTROL CANNOT BE ANSWERED WITH A WORD.
        #
        # Ashby asks "When can you start a new role" through a date picker.
        # The profile's own answer is "Immediately", which is the right thing
        # to type into a text box and is discarded by a picker -- so a
        # required field failed twice and stopped the run. The same fact
        # expressed as a date is the applicant's notice period counted from
        # today: zero days for someone immediately available.
        if _norm_kind(kind) == "date":
            start = _availability_date(facts, applicant)
            if start:
                return {"status":"planned","intent":intent,"action":"fill_text",
                        "value":start,"confidence":0.96,
                        "grounding_keys":["start_availability","notice_period_days"],
                        "short_reason":"profile availability expressed as a date"}
        value = _fact(facts, applicant, "start_availability", "notice_period_text")
        # A LIST OF STARTS IS ANSWERED FROM THE LIST. Amadeus Fire offers
        # "sofort / In einem Monat / ..."; the profile's "Immediately" was sent
        # as text into that dropdown and failed three times on a required field.
        days = _fact(facts, applicant, "notice_period_days")
        immediate = normalize_text(str(value or "")) in {
            "immediately", "immediate", "now", "as soon as possible", "asap", "ab sofort", "sofort",
        } or str(days).strip() in {"0", "0.0"}
        if options and immediate:
            wanted = {
                "immediately", "immediate", "asap", "as soon as possible", "right away", "now",
                "sofort", "ab sofort", "umgehend", "per sofort", "zum nachstmoglichen zeitpunkt",
                "immediatement", "des que possible", "inmediatamente", "lo antes posible",
                "subito", "immediatamente", "direct", "per direct", "onmiddellijk",
                "hemen", "derhal", "en kisa surede",
            }
            # The same word in every list language (Cartrack "od zaraz"): the
            # shared row table, or the model ticked all four starts.
            from ..utils import _IMMEDIATE_ROWS
            wanted |= {normalize_text(w) for w in _IMMEDIATE_ROWS}
            choice = next((opt for opt in options if normalize_text(opt) in wanted), None)
            if choice:
                return {"status":"planned","intent":intent,"action":"select_option","value":choice,
                        "confidence":0.97,"grounding_keys":["start_availability"],
                        "short_reason":"profile start availability, from the offered list"}
            # A LIST OF PERIODS: the earliest one is "as soon as possible".
            # Revolut's graduate programme offers "Early 2027 (January-June)"
            # and "Late 2027 (July-December)"; "Immediately" was typed at it.
            earliest = _earliest_period(options)
            if earliest:
                return {"status":"planned","intent":intent,"action":"select_option","value":earliest,
                        "confidence":0.95,"grounding_keys":["start_availability"],
                        "short_reason":"available immediately: the earliest offered start"}
        if options and len(options) >= 2:
            # A list that offers neither "immediately" nor dated periods is
            # read by the model, not typed at.
            return UNHANDLED
        if value not in (None, ""):
            return {"status":"planned","intent":intent,"action":"fill_text","value":str(value),
                    "confidence":0.97,"grounding_keys":["start_availability"],
                    "short_reason":"profile start availability"}

    if intent == "START_DELAY_DAYS":
        days = _fact(facts, applicant, "notice_period_days")
        if days in (None, ""):
            availability = normalize_text(_fact(facts, applicant, "start_availability") or "")
            days = 0 if availability in {"immediately", "immediate", "now", "as soon as possible", "asap"} else None
        if days is not None:
            return {"status":"planned","intent":intent,"action":"fill_number","value":str(max(0, int(float(days)))),
                    "confidence":0.995,"grounding_keys":["notice_period_days", "start_availability"],
                    "short_reason":"profile notice period converted to start delay days"}

    if intent == "REMOTE_WORK_EXPERIENCE":
        return _remote_experience(intent, options=options, facts=facts, applicant=applicant, kind=kind)

    if intent == "WEEKLY_AVAILABILITY_HOURS" and options:
        # The band that holds a 40-hour week; "49 hours or more" was sent to
        # eleven employers (2026-12-18).
        for row in options:
            nums = [int(n) for n in re.findall(r"\d{1,3}", str(row))]
            low = normalize_text(str(row))
            if (len(nums) == 2 and nums[0] <= 40 <= nums[1]) or (nums == [40]) or (
                    len(nums) == 1 and nums[0] <= 40 and re.search(r"\bor more\b|\+", str(row), re.I)) or (
                    not nums and re.search(r"\bfull ?time\b", low)):
                return {"status":"planned","intent":intent,"action":"select_option","value":str(row),
                        "confidence":0.98,"grounding_keys":["permanent_employment"],
                        "short_reason":"full-time week (40 h) in the offered band"}
        return None
    if intent == "WEEKLY_AVAILABILITY_HOURS":
        return {"status":"planned","intent":intent,"action":"fill_number","value":"40",
                "confidence":0.98,"grounding_keys":["permanent_employment"],
                "short_reason":"full-time weekly availability policy"}
    return UNHANDLED


def _remote_experience(intent, *, options, facts, applicant, kind):
    """Their remote record: hybrid (remote + on-site) at NORTHWIND and Contoso,
    about two years (user, 2026-11-20). A "first remote role" / "none" row
    is never their answer."""
    import re

    years = _fact(facts, applicant, "remote_work_experience_years")
    try:
        years = float(years)
    except (TypeError, ValueError):
        return UNHANDLED
    detail = str(_fact(facts, applicant, "remote_work_experience") or
                 f"{years:g} years of remote / hybrid work")
    grounding = ["remote_work_experience", "remote_work_experience_years"]
    rows = [str(o) for o in options or [] if str(o).strip()]
    if rows:
        def score(row: str) -> float:
            text = normalize_text(row)
            if re.search(r"\b(first|never|none|no experience|not yet|0 years?|zero|entirely on ?site|only on ?site|fully on ?site)\b", text) \
                    or re.match(r"^(no|nein|non|nee|hayir)\b", text):
                return -10.0
            if re.search(r"\bhybrid\b|\bpartly\b|\bpartially\b|\bmix", text):
                return 6.0
            numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
            if numbers:
                low = numbers[0]
                high = numbers[1] if len(numbers) > 1 else (99.0 if re.search(r"\+|more|over|plus|above", text) else low)
                if low <= years <= high:
                    return 5.0
                return 2.0 - min(abs(low - years), abs(high - years))
            if re.match(r"^(yes|ja|oui|si|sim|evet|tak)\b", text):
                return 4.0
            if re.search(r"\b(less than|under|some|limited)\b", text):
                return 1.0
            return 0.0
        best = max(rows, key=score)
        if score(best) <= 0:
            return UNHANDLED
        return {"status": "planned", "intent": intent, "action": "select_option", "value": best,
                "confidence": 0.95, "grounding_keys": grounding,
                "short_reason": "remote/hybrid record"}
    norm = _norm_kind(kind)
    if norm in {"number"}:
        return {"status": "planned", "intent": intent, "action": "fill_number", "value": str(int(years)),
                "confidence": 0.95, "grounding_keys": grounding, "short_reason": "remote/hybrid years"}
    if norm in {"checkbox"}:
        return {"status": "planned", "intent": intent, "action": "check", "value": "Yes",
                "confidence": 0.95, "grounding_keys": grounding, "short_reason": "has hybrid experience"}
    return {"status": "planned", "intent": intent, "action": "fill_text",
            "value": f"About {int(years)} years: {detail}.",
            "confidence": 0.93, "grounding_keys": grounding, "short_reason": "remote/hybrid record"}
