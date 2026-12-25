"""What a site's lists taught us, kept between jobs.

A box whose suggestion list never opens, or a country list that ignores
typing, behaves the same for every job on that host. Remembered only in the
process, the lesson was paid again by every job (11 s a box, 2026-12-25).
"""

from __future__ import annotations

from pathlib import Path
import json

from .... import obs

_DIR = Path(__file__).resolve().parents[4] / "data" / "external_runtime"


class SilentLists:
    """A set of (host, label) pairs that survives the process."""

    def __init__(self, name: str) -> None:
        self.path = _DIR / f"{name}.json"
        self.known = self._read()

    def _read(self) -> set[tuple[str, str]]:
        try:
            return {(str(h), str(label)) for h, label in json.loads(self.path.read_text(encoding="utf-8"))}
        except (OSError, ValueError, TypeError):
            return set()

    def __contains__(self, key: tuple[str, str]) -> bool:
        return key in self.known

    def add(self, key: tuple[str, str]) -> None:
        if key in self.known:
            return
        self.known |= self._read() | {key}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(sorted(self.known), ensure_ascii=False), encoding="utf-8")
        except OSError as exc:
            obs.swallowed(exc, "silent_lists.add")
