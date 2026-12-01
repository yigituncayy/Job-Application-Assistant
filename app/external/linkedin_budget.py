"""LinkedIn view budget: how much of LinkedIn the program may read.

LinkedIn restricted the account twice (2026-11-29, 2026-11-30) for "an
unusually high volume of LinkedIn profile data": ~400 job details a day,
opened back to back. Every job detail the scanner opens is one view. The
budget allows ``daily_cap`` views in any rolling 24 hours (user: 120) and at
least ``min_gap``..``max_gap`` seconds (random) between two views. Results
pages are paced by the same gap but not counted.

The record survives restarts (``data/external_runtime/linkedin_views.json``):
a restarted child must not get a fresh 120.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

DAY = 24 * 3600.0


class LinkedInBudget:
    def __init__(self, path: Path, *, daily_cap: int = 120, min_gap: float = 45.0, max_gap: float = 90.0) -> None:
        self.path = path
        self.daily_cap = max(1, int(daily_cap))
        self.min_gap = float(min_gap)
        self.max_gap = max(self.min_gap, float(max_gap))
        self._views: list[float] = []
        self._last_load = 0.0
        self._gap = 0.0
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._views = [float(x) for x in data.get("views", [])]
            self._last_load = float(data.get("last_load", 0.0))
        except (OSError, ValueError, TypeError, AttributeError):
            self._views, self._last_load = [], 0.0
        self._prune()
        self._gap = random.uniform(self.min_gap, self.max_gap)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"views": self._views, "last_load": self._last_load}), encoding="utf-8")
        except OSError:
            pass

    def _prune(self) -> None:
        cutoff = time.time() - DAY
        self._views = [t for t in self._views if t > cutoff]

    def used(self) -> int:
        self._prune()
        return len(self._views)

    def full(self) -> bool:
        return self.used() >= self.daily_cap

    def free_at(self) -> float:
        """Epoch second when the next view is allowed by the daily cap."""
        self._prune()
        if len(self._views) < self.daily_cap:
            return time.time()
        return sorted(self._views)[len(self._views) - self.daily_cap] + DAY + 1

    def wait_seconds(self) -> float:
        """Seconds until the pace allows the next LinkedIn load."""
        return max(0.0, self._last_load + self._gap - time.time())

    def record(self, *, view: bool) -> None:
        now = time.time()
        self._last_load = now
        self._gap = random.uniform(self.min_gap, self.max_gap)
        if view:
            self._views.append(now)
        self._prune()
        self._save()
