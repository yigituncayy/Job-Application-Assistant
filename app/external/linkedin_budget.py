"""LinkedIn view budget: how much of LinkedIn the program may read.

LinkedIn restricted the account twice (2026-11-29, 2026-11-30) for "an
unusually high volume of LinkedIn profile data": ~400 job details a day,
opened back to back. The day's goal is ``daily_tries`` application tries (user,
2026-12-04: 120 tries, not 120 openings); an advert that is opened and dropped
is not a try. Every job detail the scanner opens is one view, and ``daily_cap``
views in any rolling 24 hours is the safety ceiling (200, half of what got the
account restricted). Views are at least ``min_gap``..``max_gap`` seconds (random) between two views. Results
pages are paced by the same gap but not counted.

The record survives restarts (``data/external_runtime/linkedin_views.json``):
a restarted child must not get a fresh day.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

DAY = 24 * 3600.0


class LinkedInBudget:
    def __init__(self, path: Path, *, daily_cap: int = 200, daily_tries: int = 120,
                 min_gap: float = 45.0, max_gap: float = 90.0) -> None:
        self.path = path
        # 0 = no daily limit, only the gap between loads (user, 2026-12-11).
        self.daily_cap = max(0, int(daily_cap))
        self.daily_tries = max(0, int(daily_tries))
        self.min_gap = float(min_gap)
        self.max_gap = max(self.min_gap, float(max_gap))
        self._views: list[float] = []
        self._tries: list[float] = []
        self._last_load = 0.0
        self._gap = 0.0
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._views = [float(x) for x in data.get("views", [])]
            self._tries = [float(x) for x in data.get("tries", [])]
            self._last_load = float(data.get("last_load", 0.0))
        except (OSError, ValueError, TypeError, AttributeError):
            self._views, self._tries, self._last_load = [], [], 0.0
        self._prune()
        self._gap = random.uniform(self.min_gap, self.max_gap)

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"views": self._views, "tries": self._tries, "last_load": self._last_load}), encoding="utf-8")
        except OSError:
            pass

    def _prune(self) -> None:
        cutoff = time.time() - DAY
        self._views = [t for t in self._views if t > cutoff]
        self._tries = [t for t in self._tries if t > cutoff]

    def used(self) -> int:
        self._prune()
        return len(self._views)

    def tries(self) -> int:
        self._prune()
        return len(self._tries)

    def record_try(self) -> None:
        self._tries.append(time.time())
        self._prune()
        self._save()

    def full(self, queued: int = 0) -> bool:
        """No more openings: the ceiling is reached, or the tries made and the
        links already waiting in the queue cover the day's goal."""
        return bool((self.daily_cap and self.used() >= self.daily_cap)
                    or (self.daily_tries and self.tries() + queued >= self.daily_tries))

    def free_at(self) -> float:
        """Epoch second when the next view is allowed (empty queue)."""
        self._prune()
        free = time.time()
        for stamps, limit in ((self._views, self.daily_cap), (self._tries, self.daily_tries)):
            if limit and len(stamps) >= limit:
                free = max(free, sorted(stamps)[len(stamps) - limit] + DAY + 1)
        return free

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
