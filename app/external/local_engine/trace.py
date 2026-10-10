"""Whether the run writes its timing trace ([FIELD-TIME], [STEP-TIME], [AI-CALL]).

Off by default: the per-field clock, its summaries and their obs events are
for a supervised analysis run, and they slowed the user's own runs. Turned on
with ``local_fallback.timing_trace`` (or EAA_TIMING_TRACE=1) while Claude
watches, and off again at the end of that session.
"""

from __future__ import annotations

import os

_enabled = False


def set_enabled(on: bool) -> None:
    global _enabled
    _enabled = bool(on)


def enabled() -> bool:
    return _enabled or os.environ.get("EAA_TIMING_TRACE") == "1"
