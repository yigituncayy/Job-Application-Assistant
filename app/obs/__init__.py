from __future__ import annotations

"""Shared observability layer for every engine in this project.

Deliberately placed beside ``app/browser.py`` and ``app/country_pay.py``: it is
infrastructure both the Easy Apply path and the external ATS path may import,
and it holds no engine-specific logic, so it does not breach the isolation
rule in CLAUDE.md.

Why this exists
---------------
The project emitted 652 ``print()`` calls, 216 of which contain Turkish
characters, and Windows hands Python a cp1252 stream whenever stdout is
redirected.  Every attempt to capture a run to a file therefore died on the
first ``ı``.  On top of that, 731 ``except Exception`` blocks -- 202 of them
bare ``pass`` -- discarded the evidence of what actually went wrong.  The
result was a codebase where the only way to diagnose anything was to watch a
console window in real time, which is why fixes could only ever be additive.

This layer makes runs durable and queryable without changing any behaviour.
"""

from .api import (
    LOG_ROOT,
    add_listener,
    bind,
    clear_current,
    error,
    event,
    remove_listener,
    set_current,
    set_permanent,
    setup,
    shutdown,
    summary,
    swallowed,
    timed,
)
from .context import new_run_id
from .redact import scrub

__all__ = [
    "LOG_ROOT",
    "add_listener",
    "bind",
    "clear_current",
    "error",
    "event",
    "new_run_id",
    "remove_listener",
    "scrub",
    "set_current",
    "set_permanent",
    "setup",
    "shutdown",
    "summary",
    "swallowed",
    "timed",
]
