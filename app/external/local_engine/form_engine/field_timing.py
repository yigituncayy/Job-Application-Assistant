"""Where the time of one form pass went, field by field.

The fill loop handles one field per turn: observe the page, decide the
answer (profile, policy or a model call), write it. ``[PERF] ordered field
fill`` only said how long the whole page took; a 90 s page could not say
whether one dropdown search or six model calls ate it.

Each turn is charged to the field it handled, split into phases:

* ``observe`` -- page read and field preparation (option discovery)
* ``decide``  -- choosing the answer, model calls included
* ``write``   -- typing/clicking and verifying
* ``other``   -- everything after that in the same turn

A field visited again (a revert, a retry) adds to its own line. Turns that
handle no field (dial recheck, rescans) go to ``(sayfa)``.

Output: ``[FIELD-SLOW]`` for a single turn over ``SLOW_TURN_S``, one
``[FIELD-TIME]`` summary per pass, and a ``field.timing`` obs event per
field, which ``tools/logs.py fields`` aggregates across runs.
"""

from __future__ import annotations

import time
from typing import Any

from .... import obs

SLOW_TURN_S = 5.0
SUMMARY_MIN_S = 1.5
PAGE = "(sayfa)"
_PHASES = ("observe", "decide", "write", "other")
_PHASE_TR = {"observe": "gözlem", "decide": "karar", "write": "yazım", "other": "diğer"}


class NullClock:
    """The clock when the timing trace is off: every hook is free."""

    def next_turn(self) -> None: ...
    def bind(self, field: Any) -> None: ...
    def mark(self, phase: str, *, ai: bool = False) -> None: ...
    def finish(self) -> None: ...


def make_clock() -> "FieldClock | NullClock":
    from ..trace import enabled
    return FieldClock() if enabled() else NullClock()


class FieldClock:
    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.rows: dict[str, dict[str, Any]] = {}
        self._turn: dict[str, Any] | None = None

    # -- one turn of the fill loop ------------------------------------------
    def next_turn(self) -> None:
        self._close_turn()
        now = time.perf_counter()
        self._turn = {"label": PAGE, "kind": "", "t0": now, "last": now,
                      "phases": dict.fromkeys(_PHASES, 0.0), "ai": False}

    def bind(self, field: Any) -> None:
        """The turn is about this field; time so far was observation."""
        if self._turn is None:
            self.next_turn()
        self.mark("observe")
        self._turn["label"] = str(getattr(field, "label", "") or "")[:120] or "(etiketsiz)"
        self._turn["kind"] = str(getattr(field, "kind", "") or "")

    def mark(self, phase: str, *, ai: bool = False) -> None:
        if self._turn is None:
            return
        now = time.perf_counter()
        self._turn["phases"][phase] += now - self._turn["last"]
        self._turn["last"] = now
        if ai:
            self._turn["ai"] = True

    def _close_turn(self) -> None:
        turn, self._turn = self._turn, None
        if turn is None:
            return
        now = time.perf_counter()
        turn["phases"]["other"] += now - turn["last"]
        total = now - turn["t0"]
        row = self.rows.setdefault(turn["label"], {
            "kind": turn["kind"], "total": 0.0, "visits": 0, "ai": False,
            "phases": dict.fromkeys(_PHASES, 0.0),
        })
        row["total"] += total
        row["visits"] += 1
        row["ai"] = row["ai"] or turn["ai"]
        for phase, value in turn["phases"].items():
            row["phases"][phase] += value
        if total >= SLOW_TURN_S:
            print(f"      [FIELD-SLOW] {turn['label'][:60]}: {total:.1f}s ({_split(turn['phases'])})"
                  + (" [AI]" if turn["ai"] else ""))

    # -- end of the pass -----------------------------------------------------
    def finish(self) -> None:
        self._close_turn()
        elapsed = time.perf_counter() - self.started
        for label, row in self.rows.items():
            obs.event(
                "field.timing",
                label=label,
                kind=row["kind"],
                ms=int(row["total"] * 1000),
                visits=row["visits"],
                ai=row["ai"],
                **{f"{p}_ms": int(v * 1000) for p, v in row["phases"].items()},
            )
        slow = sorted(
            ((label, row) for label, row in self.rows.items() if row["total"] >= SUMMARY_MIN_S),
            key=lambda item: item[1]["total"], reverse=True,
        )[:6]
        if not self.rows:
            return
        parts = [
            f"{label[:40]} {row['total']:.1f}s"
            + (f" x{row['visits']}" if row["visits"] > 1 else "")
            + f" ({_dominant(row['phases'])}{', AI' if row['ai'] else ''})"
            for label, row in slow
        ]
        print(
            f"      [FIELD-TIME] geçiş {elapsed:.1f}s, {len(self.rows)} alan"
            + ("; en yavaş: " + " | ".join(parts) if parts else "")
        )


def _split(phases: dict[str, float]) -> str:
    return " / ".join(f"{_PHASE_TR[p]} {v:.1f}" for p, v in phases.items() if v >= 0.05)


def _dominant(phases: dict[str, float]) -> str:
    phase, value = max(phases.items(), key=lambda item: item[1])
    return f"{_PHASE_TR[phase]} {value:.1f}s"
