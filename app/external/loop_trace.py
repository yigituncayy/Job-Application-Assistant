"""The job's own log, read for a loop: the same steps again and nothing new.

The stall clock (``unattended.Guard``) sees answers and pages; a widget ladder,
an upload menu opened again and again, or a second pass over a form that did
not change all "work" without either, and 26 jobs spent 109 minutes that way on
2026-12-12. Here every step the engine reports is a fingerprint (numbers, links
and paths removed). ``MIN_REPEATS`` known steps in a row over ``MIN_SECONDS``
with no unknown one between them is a loop. A quiet wait (a page loading, a
model answering, the inbox being read) writes no steps and is never one.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

#: Measured on 120 jobs (2026-12-11/12): 29 of 62 loops seen, no submitted job lost;
#: at 15 s two submitted ones would have been.
MIN_SECONDS = 20.0
MIN_REPEATS = 6
#: A job is broken out of a loop once and left at the next one; a break after
#: which the page agent really moved the page earns one more.
MAX_BREAKS = 2

_SKIP_EVENTS = ("dom.", "ai.call", "field.timing", "unattended.", "linkedin.", "process.", "browser.tab_selected")
_SKIP_TAGS = {"PERF", "AI-CONTEXT", "AI-PAYLOAD", "LINKEDIN", "SHADOW-FAST", "AI-HEALTH"}
_WAITING = re.compile(r"mailbox|verification_hold|verify_by_email|gelen kutusu|offline|internet", re.I)
_IDENTITY = {"ts", "time", "level", "event", "engine", "run_id", "job_id", "ats", "stream",
             "duration_ms", "occurrence", "fields", "field"}


def _plain(text: Any, *, digits: bool = False) -> str:
    text = re.sub(r"https?://\S+", "<url>", str(text).casefold())
    text = re.sub(r"[a-z]:\\\S+", "<path>", text)
    return (text if digits else re.sub(r"\d+", "#", text))[:160].strip()


def _page_name(url: str) -> str:
    """Address without session tokens; a short parameter (tab=3, step=2) stays."""
    base, _, query = url.casefold().partition("?")
    kept = sorted(p for p in re.split(r"[&#]", query) if 0 < len(p.partition("=")[2]) <= 12)
    return (base.split("#")[0][-120:] + "?" + "&".join(kept))[:160]


def fingerprint(record: dict[str, Any], *, count: int = 1) -> tuple | None:
    """What this record says the engine did; None for a record that says nothing.

    ``count`` tells the same answer in another ROW apart (medmix: 23 skill rows).
    """
    name = str(record.get("event") or "")
    if not name or name.startswith(_SKIP_EVENTS):
        return None
    if name == "console":
        tag, msg = str(record.get("tag") or ""), str(record.get("msg") or "").strip()
        if not msg or tag in _SKIP_TAGS or "GÖZETİMSİZ" in msg:
            return None
        # Reaching a new place of a long page is a step of its own.
        if tag == "ORDERED-SCROLL":
            return ("say", tag, msg.split("container=")[-1][:160])
        # THE NEXT TAB IS NEW. PeopleAdmin's "edit?tab=2 ... tab=6" read as one
        # address, and an application moving a tab every 4 s was dropped as a
        # loop (College of New Caledonia, 2026-12-24).
        page = re.search(r"ad[ıi]m \d+: (https?://\S+)", msg)
        if page:
            return ("say", "PAGE", _page_name(page.group(1)))
        # AN ANSWER'S NUMBER IS THE ANSWER. "Start Date Year: 2025" in the job
        # row read as the school row's "2020" again, and J.D. Irving's healthy
        # fill was dropped as a loop (2026-12-20). The same value again is
        # still a repeat.
        return ("say", tag, _plain(msg, digits=tag == "ROW" or msg.startswith("✓")))
    if name == "form.detected":
        return (name, _plain(str(record.get("url") or "").split("?")[0]),
                str(record.get("unanswered_count")), str(record.get("field_count")))
    said = {k: v for k, v in record.items() if k not in _IDENTITY}
    return (name, _plain(json.dumps(said, ensure_ascii=False, default=str, sort_keys=True),
                         digits=name == "field.filled"), count)


class LoopTrace:
    """One job's steps. ``note`` every record, then ask ``looping``."""

    def __init__(self, now: float) -> None:
        self.known: set[tuple] = set()
        self.breaks = 0
        self.allowed = 1
        self.restart(now)

    def rescued(self) -> None:
        self.allowed = min(MAX_BREAKS, self.allowed + 1)

    def restart(self, now: float) -> None:
        """The clock starts again; what was already done stays known."""
        self.new_at = now
        self.repeats: Counter = Counter()

    def note(self, record: dict[str, Any], now: float, *, count: int = 1) -> None:
        name = str(record.get("event") or "")
        # A send in progress and a wait of the engine's own are not repeats.
        if name == "apply.submit_attempted" or _WAITING.search(
                f"{name} {record.get('msg') or ''} {record.get('where') or ''} {record.get('site') or ''}"):
            self.restart(now)
            return
        step = fingerprint(record, count=count)
        if step is None:
            return
        if step in self.known:
            self.repeats[step] += 1
        else:
            self.known.add(step)
            self.restart(now)

    def looping(self, now: float) -> str:
        """Why this is a loop, naming the repeated steps; "" when it is not."""
        if now - self.new_at < MIN_SECONDS or sum(self.repeats.values()) < MIN_REPEATS:
            return ""
        return (f"{int(now - self.new_at)} sn boyunca yalnız bilinen adımlar tekrarlandı: "
                + "; ".join(f"{self._say(step)} ×{n}" for step, n in self.repeats.most_common(3)))

    @staticmethod
    def _say(step: tuple) -> str:
        if step[0] == "say":
            return f"{step[1]} {step[2]}".strip()[:70]
        label = re.search(r'"(?:label|text|where|reason)": "([^"]+)"', str(step[1]))
        return f"{step[0]} {label.group(1) if label else ''}".strip()[:70]
