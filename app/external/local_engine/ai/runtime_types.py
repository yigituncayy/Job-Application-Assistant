"""Recovery request/report records and progress stall tracking."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from .progress import ProgressEvidence
from .types import ProgressFingerprint


@dataclass(slots=True)
class RecoveryRequest:
    """What the runtime knows at the moment it gives up deterministically."""

    job_id: str = ""
    host: str = ""
    ats: str = ""
    stage: str = ""
    url: str = ""
    trigger: str = ""
    failure_message: str = ""
    adapter_status: str = ""
    exception_name: str = ""
    deterministic_attempts: int = 0
    suspect_stored_answer: bool = False
    visual_ambiguity: bool = False
    known_facts: dict[str, Any] = field(default_factory=dict)
    allowed_fact_keys: list[str] | None = None
    recent_events: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RecoveryReport:
    """Result handed back to the runtime. ``resumed`` is the only field the
    deterministic loop needs in order to decide whether to continue."""

    resumed: bool = False
    outcome: str = "SKIPPED"
    incident_id: str = ""
    used_model: bool = False
    zero_token: bool = False
    evidence: ProgressEvidence | None = None
    learning: str = ""
    notes: list[str] = field(default_factory=list)
    totals: dict[str, int] = field(default_factory=dict)


class StallTracker:
    """Same-structural-state detection across recovery attempts.

    Keyed on the observation fingerprint, so two different jobs showing the
    same broken form count as the same stall shape while a genuinely changed
    page resets the counter.
    """

    def __init__(self, same_state_limit: int = 2, stall_seconds: int = 20) -> None:
        self.same_state_limit = int(same_state_limit)
        self.stall_seconds = int(stall_seconds)
        self._last_key: str = ""
        self._count = 0
        self._first_seen = 0.0

    def observe(self, fingerprint: ProgressFingerprint) -> None:
        key = str(fingerprint.as_tuple())
        now = time.time()
        if key == self._last_key:
            self._count += 1
        else:
            self._last_key = key
            self._count = 1
            self._first_seen = now

    @property
    def repeats(self) -> int:
        return self._count

    @property
    def stalled(self) -> bool:
        if self._count >= self.same_state_limit:
            return True
        if self._first_seen and self.stall_seconds:
            return (time.time() - self._first_seen) >= self.stall_seconds
        return False

    def reset(self) -> None:
        self._last_key = ""
        self._count = 0
        self._first_seen = 0.0
