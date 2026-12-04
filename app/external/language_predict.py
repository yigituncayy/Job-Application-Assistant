"""Will this LinkedIn card's advert be in a local language? Learned from the database.

A job opened only to be skipped for its language spends one of the day's few
LinkedIn views: 53 of 118 on 2026-12-03/04, most of them with an English title
("System Engineer (m/w/d)", Darmstadt). The database knows how ~26,000 earlier
cards turned out, so the title's words, the place and the company's own past
adverts say it beforehand (naive Bayes; no model call, no request).
"""

from __future__ import annotations

import math
import re
import sqlite3
from typing import Iterable

from .. import obs

_LOCAL, _ENGLISH = 1, 0
#: Predicted local only when this sure: a wrong skip is a lost application.
THRESHOLD = 0.95


def features(title: str, location: str) -> set[str]:
    text = str(title or "").casefold()
    out = {f"t:{w}" for w in re.findall(r"[^\W\d_]{2,}", text)}
    marker = re.search(r"\(\s*((?:[a-z]\s*/\s*){1,3}[a-z]|all genders?|gn)\s*\)", text)
    if marker:
        out.add("m:" + re.sub(r"\s", "", marker.group(1)))
    place = re.sub(r"\([^)]*\)", " ", str(location or "").casefold())
    parts = [p.strip() for p in place.split(",") if p.strip()]
    out.update(f"l:{p}" for p in parts)
    if re.search(r"\(\s*remote\s*\)", str(location or ""), re.I):
        out.add("l:remote")
    return out


def _company_bucket(local: int, english: int) -> str:
    if not local and not english:
        return "c:new"
    share = local / (local + english)
    size = "1" if local + english == 1 else "few" if local + english < 5 else "many"
    return f"c:{size}:{'local' if share >= 0.8 else 'mixed' if share > 0.2 else 'english'}"


class LanguagePredictor:
    def __init__(self) -> None:
        self._counts: tuple[dict[str, int], dict[str, int]] = ({}, {})
        self._totals = [0, 0]
        self._company: dict[str, list[int]] = {}

    @classmethod
    def from_rows(cls, rows: Iterable[tuple[str, str, str, int]]) -> "LanguagePredictor":
        """Rows (company, title, location, was_local), oldest first."""
        self = cls()
        for company, title, location, local in rows:
            self.learn(company, title, location, bool(local))
        return self

    @classmethod
    def from_db(cls, conn: sqlite3.Connection) -> "LanguagePredictor":
        rows = conn.execute(
            "SELECT company, title, location, "
            "CASE WHEN last_error LIKE 'Advert language%' OR last_error LIKE 'Form dili%' THEN 1 ELSE 0 END "
            "FROM external_jobs WHERE linkedin_job_id NOT LIKE 'indeed%' AND COALESCE(title,'')<>'' AND "
            "(last_error LIKE 'Advert language%' OR last_error LIKE 'Form dili%' OR "
            " (external_url LIKE 'http%' AND external_url NOT LIKE '%linkedin.com%')) ORDER BY discovered_at")
        return cls.from_rows(tuple(r) for r in rows)

    def learn(self, company: str, title: str, location: str, local: bool) -> None:
        side = _LOCAL if local else _ENGLISH
        history = self._company.setdefault(str(company or "").casefold().strip(), [0, 0])
        for name in features(title, location) | {_company_bucket(history[_LOCAL], history[_ENGLISH])}:
            self._counts[side][name] = self._counts[side].get(name, 0) + 1
        self._totals[side] += 1
        history[side] += 1

    def probability(self, company: str, title: str, location: str) -> float:
        """How likely the advert is in a local language (0..1)."""
        if min(self._totals) < 500:
            return 0.0  # too little history to skip anything on
        history = self._company.get(str(company or "").casefold().strip(), [0, 0])
        score = math.log(self._totals[_LOCAL] / self._totals[_ENGLISH])
        for name in features(title, location) | {_company_bucket(history[_LOCAL], history[_ENGLISH])}:
            local, english = self._counts[_LOCAL].get(name, 0), self._counts[_ENGLISH].get(name, 0)
            if local + english < 4:
                continue
            score += math.log((local + 1.0) / (self._totals[_LOCAL] + 2.0)) - math.log(
                (english + 1.0) / (self._totals[_ENGLISH] + 2.0))
        return 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, score))))


def load(conn: sqlite3.Connection) -> LanguagePredictor:
    try:
        return LanguagePredictor.from_db(conn)
    except Exception as exc:  # noqa: BLE001 - without it every card is opened, as before
        obs.swallowed(exc, "language_predict.load")
        return LanguagePredictor()
