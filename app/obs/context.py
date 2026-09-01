from __future__ import annotations

"""Ambient correlation fields carried alongside every log record.

Without these, a log line saying ``option not found`` is unusable: there is no
way to tell which job, which form field, or even which of the three engines
produced it.  With them, ``tools/logs.py`` can group a whole run by job_id and
show the exact field that stalled.

``contextvars`` rather than globals so the Easy and External engines stay
independent if they are ever run in one process, and so a thread spawned by
Playwright inherits the binding it was created under.
"""

import contextvars
import os
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

_CONTEXT: contextvars.ContextVar[dict[str, Any]] = contextvars.ContextVar(
    "obs_context", default={}
)

#: Process-wide fields (engine, run_id).  Deliberately *not* a ContextVar:
#: a thread started later gets the ContextVar's default rather than a copy of
#: the main thread's context, so Playwright's own threads and the Shortlist MCP
#: reader thread were emitting records with no engine and no run_id at all.
#: These two fields identify the process, so a plain dict is the correct scope.
_PERMANENT: dict[str, Any] = {}

#: Fields promoted to top-level columns in the JSONL record.
CORRELATION_KEYS = ("engine", "run_id", "job_id", "ats", "step", "field")


def new_run_id() -> str:
    """Short, sortable, collision-free per-process run identifier."""
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{uuid.uuid4().hex[:4]}"


def current() -> dict[str, Any]:
    merged = dict(_PERMANENT)
    try:
        merged.update(_CONTEXT.get())
    except Exception:
        pass
    return merged


def set_permanent(**fields: Any) -> None:
    """Bind fields for the remainder of the process, across every thread."""
    try:
        _PERMANENT.update({k: v for k, v in fields.items() if v is not None})
    except Exception:
        pass


def set_current(**fields: Any) -> None:
    """Replace ambient fields for the *current* unit of work.

    For a sequential loop that handles one job at a time -- which is exactly
    what ``LinkedInApplyBot.run`` is -- overwriting ``job_id`` on each
    iteration is both correct and the only option that does not require
    re-indenting the whole hundred-line body into a ``with`` block.

    Use ``bind()`` instead wherever a scoped block is natural; use this only
    at the top of a loop iteration.
    """
    set_permanent(**fields)


def clear_current(*names: str) -> None:
    """Drop ambient fields set by :func:`set_current`."""
    for name in names:
        try:
            _PERMANENT.pop(name, None)
        except Exception:
            pass


@contextmanager
def bind(**fields: Any) -> Iterator[None]:
    """Scope correlation fields to a block.

        with obs.bind(job_id=job.job_id, ats="workday"):
            ...
    """
    token = None
    try:
        merged = dict(_CONTEXT.get())
        merged.update({k: v for k, v in fields.items() if v is not None})
        token = _CONTEXT.set(merged)
    except Exception:
        pass
    try:
        yield
    finally:
        if token is not None:
            try:
                _CONTEXT.reset(token)
            except Exception:
                pass
