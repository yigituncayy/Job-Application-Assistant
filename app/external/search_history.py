"""When each LinkedIn search was last read to the end.

Every rotation asked for the past week again: 27 pages and 278 cards for 20
new adverts (2026-12-26). A search finished two days ago only needs what was
posted since; a full week is still read once every seven days, so a job that
rested after a failure is met again.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Iterable

from .. import obs

_FILE = Path(__file__).resolve().parents[2] / "data" / "external_runtime" / "search_history.json"
_WEEK = 604_800
_MARGIN = 6 * 3_600
_VARIES = {"f_tpr", "sortby", "start"}


def key(pairs: Iterable[tuple[str, str]]) -> str:
    return "&".join(sorted(f"{k.casefold()}={str(v).strip().casefold()}" for k, v in pairs
                           if k.casefold() not in _VARIES))


def _read() -> dict[str, Any]:
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(data: dict[str, Any]) -> None:
    try:
        _FILE.parent.mkdir(parents=True, exist_ok=True)
        temp = _FILE.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        temp.replace(_FILE)
    except OSError as exc:
        obs.swallowed(exc, "search_history.write")


def _span(pairs: Iterable[tuple[str, str]]) -> float:
    """The seconds back the search reaches; no date filter reaches everything."""
    raw = next((str(v) for k, v in pairs if k.casefold() == "f_tpr"), "")
    found = re.fullmatch(r"r(\d+)", raw)
    return float(found.group(1)) if found else float("inf")


def started(pairs: Iterable[tuple[str, str]], now: float | None = None) -> None:
    """The search is open; a restart that resumes it keeps the first time."""
    pairs, now, data = list(pairs), now or time.time(), _read()
    row = data.setdefault(key(pairs), {})
    if not row.get("started") or now - float(row["started"]) > 86_400:
        row["started"], row["span"] = now, min(_span(pairs), 10 * _WEEK)
        _write(data)


def finished(pairs: Iterable[tuple[str, str]]) -> None:
    """Read to the end: everything posted before it started is covered."""
    data = _read()
    row = data.get(key(pairs))
    if not row or not row.get("started"):
        return
    begun, span = float(row.pop("started")), float(row.pop("span", 0) or 0)
    if span >= _WEEK:
        row["full"] = begun
    if span >= _WEEK or begun - span <= float(row.get("done") or 0):
        row["done"] = begun
    _write(data)


def was_read(pairs: Iterable[tuple[str, str]]) -> bool:
    return bool((_read().get(key(pairs)) or {}).get("done"))


def window(pairs: Iterable[tuple[str, str]], default: str, now: float | None = None) -> str:
    """The f_TPR for the next run of this search: only what is new since."""
    now = now or time.time()
    row = _read().get(key(pairs)) or {}
    if default != f"r{_WEEK}" or not row.get("done") or now - float(row.get("full") or 0) > _WEEK:
        return default
    return f"r{int(min(_WEEK, max(86_400, now - float(row['done']) + _MARGIN)))}"
