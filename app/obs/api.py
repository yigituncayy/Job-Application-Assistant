from __future__ import annotations

"""Public observability API.

Usage at a process entry point::

    from app import obs
    obs.setup("easy")          # UTF-8 streams, run file, stdout tee, hooks

Usage inside the engines::

    with obs.bind(job_id=job.job_id, ats="workday"):
        obs.event("field.filled", field=key, value_kind="phone")

    try:
        risky()
    except Exception as exc:
        obs.swallowed(exc, "phone_prefix_probe")   # replaces the bare pass

Everything here is failure-tolerant by construction.  If the sink is dead,
calls become no-ops rather than exceptions: instrumentation must never be the
reason a run dies.
"""

import atexit
import os
import platform
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import context as _context
from .encoding import force_utf8_streams, safe_text
from .redact import scrub
from .sink import JsonlSink, sweep
from .tee import TeeStream, split_tag

LOG_ROOT = Path(__file__).resolve().parents[2] / "data" / "logs"

#: Distinct JSONL records emitted per swallow site before it goes silent.
#: The running total is still counted and reported in the shutdown summary,
#: so a swallow inside a hot loop cannot flood the file.
SWALLOW_SAMPLE_LIMIT = 20

#: Re-entrant, like the sink and tee locks: a Ctrl+C handler that prints runs
#: on the main thread in the middle of whatever log write it interrupted.
_LOCK = threading.RLock()
_SINK: JsonlSink | None = None
_ACTIVE = False
_STARTED_AT = 0.0
_COUNTS: dict[str, int] = {}
_SWALLOWS: dict[tuple[str, str, str], int] = {}
_ORIGINAL_STDOUT: Any = None
_ORIGINAL_STDERR: Any = None
_ORIGINAL_EXCEPTHOOK: Any = None


# --------------------------------------------------------------------------
# record construction
# --------------------------------------------------------------------------
def _record(level: str, event_name: str, fields: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    record: dict[str, Any] = {
        "ts": round(now, 3),
        "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)),
        "level": level,
        "event": event_name,
    }
    ctx = _context.current()
    for key in _context.CORRELATION_KEYS:
        if ctx.get(key) is not None:
            record[key] = ctx[key]
    for key, value in fields.items():
        if key in record or value is None:
            continue
        if isinstance(value, (int, float, bool)):
            record[key] = value
        elif isinstance(value, (list, dict)):
            record[key] = value
        else:
            record[key] = scrub(safe_text(value, 2000))
    return record


#: In-process observers of every record (the unattended guard reads the run's
#: progress from the same events the log keeps). A listener never breaks a run.
_LISTENERS: list[Any] = []


def add_listener(fn: Any) -> None:
    """Call ``fn(record)`` for every record emitted, on the emitting thread."""
    with _LOCK:
        if fn not in _LISTENERS:
            _LISTENERS.append(fn)


def remove_listener(fn: Any) -> None:
    with _LOCK:
        if fn in _LISTENERS:
            _LISTENERS.remove(fn)


def _emit(level: str, event_name: str, fields: dict[str, Any], *, force: bool = False) -> None:
    if _LISTENERS:
        try:
            record = _record(level, event_name, fields)
        except Exception:
            record = None
        if record is not None:
            for listener in list(_LISTENERS):
                try:
                    listener(record)
                except Exception:
                    pass
    if not _ACTIVE or _SINK is None:
        return
    try:
        with _LOCK:
            _COUNTS[level] = _COUNTS.get(level, 0) + 1
        _SINK.write(_record(level, event_name, fields), force=force)
    except Exception:
        pass


# --------------------------------------------------------------------------
# public surface
# --------------------------------------------------------------------------
def event(name: str, *, level: str = "INFO", **fields: Any) -> None:
    """Record one structured event."""
    _emit(level, name, fields)


def error(name: str, *, exc: BaseException | None = None, **fields: Any) -> None:
    """Record a real failure. Always written, even past the byte budget."""
    if exc is not None:
        fields.setdefault("error_type", type(exc).__name__)
        fields.setdefault("error", str(exc))
        try:
            formatted = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            fields.setdefault("traceback", formatted[-4000:])
        except Exception:
            pass
    _emit("ERROR", name, fields, force=True)


def _both_ends(text: str, head: int = 220, tail: int = 380) -> str:
    """A click error names what covered the button on its LAST lines."""
    return text if len(text) <= head + tail else f"{text[:head]} … {text[-tail:]}"


def swallowed(exc: BaseException, where: str = "", **fields: Any) -> None:
    """Record an exception that is being deliberately ignored.

    This is the replacement for the 202 ``except Exception: pass`` blocks.
    Behaviour is unchanged, the exception stays swallowed, but the swallow
    stops being invisible: the shutdown summary can then rank which guards
    actually fire against real ATS pages and which have never run at all.

    Called from 232 sites, some inside per-field retry loops, so the inactive
    path exits before touching the frame stack or the lock.
    """
    if not _ACTIVE:
        return
    try:
        frame = sys._getframe(1)
        site = f"{Path(frame.f_code.co_filename).name}:{frame.f_lineno}"
        func = frame.f_code.co_name
    except Exception:
        site, func = "?", "?"

    key = (site, type(exc).__name__, where)
    with _LOCK:
        seen = _SWALLOWS.get(key, 0) + 1
        _SWALLOWS[key] = seen

    if seen <= SWALLOW_SAMPLE_LIMIT:
        payload = {
            "site": site,
            "func": func,
            "where": where,
            "error_type": type(exc).__name__,
            "error": _both_ends(str(exc)),
            "occurrence": seen,
        }
        payload.update(fields)
        _emit("DEBUG", "exception.swallowed", payload)


@contextmanager
def timed(name: str, *, warn_ms: int | None = None, **fields: Any) -> Iterator[dict[str, Any]]:
    """Measure a block and emit its duration.

        with obs.timed("dom.extract_fields", warn_ms=500):
            fields = self.extract_fields()
    """
    started = time.perf_counter()
    extra: dict[str, Any] = {}
    status = "ok"
    try:
        yield extra
    except BaseException as exc:
        status = "error"
        fields.setdefault("error_type", type(exc).__name__)
        raise
    finally:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        level = "INFO"
        if status == "error":
            level = "ERROR"
        elif warn_ms is not None and elapsed_ms >= warn_ms:
            level = "WARNING"
        merged = {"duration_ms": elapsed_ms, "status": status}
        merged.update(fields)
        merged.update(extra)
        _emit(level, name, merged)


bind = _context.bind
set_permanent = _context.set_permanent
set_current = _context.set_current
clear_current = _context.clear_current


# --------------------------------------------------------------------------
# lifecycle
# --------------------------------------------------------------------------
def _console_emit(stream_name: str, line: str) -> None:
    # stderr is WARNING, not ERROR. Playwright's driver writes teardown noise
    # there -- one real run produced nine "socket.send() raised exception."
    # lines while shutting down cleanly, which showed up as nine errors in the
    # run summary. Genuine failures arrive through obs.error() and
    # process.uncaught, both of which are ERROR by construction.
    tag, message = split_tag(line)
    _emit(
        "WARNING" if stream_name == "stderr" else "INFO",
        "console",
        {"stream": stream_name, "tag": tag or None, "msg": message},
    )


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    try:
        error(
            "process.uncaught",
            exc=exc_value if isinstance(exc_value, BaseException) else None,
            exc_type_name=getattr(exc_type, "__name__", "?"),
        )
        shutdown()
    except Exception:
        pass
    if callable(_ORIGINAL_EXCEPTHOOK):
        _ORIGINAL_EXCEPTHOOK(exc_type, exc_value, exc_tb)


def setup(
    engine: str,
    *,
    tee_console: bool = True,
    log_root: Path | None = None,
) -> str:
    """Install the logging system for this process. Returns the run id.

    Safe to call twice; the second call is a no-op.
    """
    global _SINK, _ACTIVE, _STARTED_AT, _ORIGINAL_STDOUT, _ORIGINAL_STDERR
    global _ORIGINAL_EXCEPTHOOK

    if _ACTIVE:
        return str(_context.current().get("run_id", ""))

    force_utf8_streams()

    base = log_root or LOG_ROOT
    root = base / engine
    run_id = _context.new_run_id()
    _context.set_permanent(engine=engine, run_id=run_id)

    swept = sweep(base)

    log_file = root / f"{run_id}.jsonl"
    try:
        _SINK = JsonlSink(log_file)
    except Exception:
        _SINK = None

    _ACTIVE = _SINK is not None
    _STARTED_AT = time.time()
    if not _ACTIVE:
        return run_id

    event(
        "process.start",
        engine=engine,
        pid=os.getpid(),
        argv=" ".join(sys.argv),
        python=sys.version.split()[0],
        platform=platform.platform(),
        cwd=os.getcwd(),
        stdout_encoding=getattr(sys.stdout, "encoding", "?"),
        log_file=str(log_file),
        swept_files=swept.get("removed", 0),
        swept_bytes=swept.get("freed_bytes", 0),
    )

    if tee_console:
        _ORIGINAL_STDOUT = sys.stdout
        _ORIGINAL_STDERR = sys.stderr
        try:
            sys.stdout = TeeStream(sys.stdout, _console_emit, stream_name="stdout")
            sys.stderr = TeeStream(sys.stderr, _console_emit, stream_name="stderr")
        except Exception:
            sys.stdout = _ORIGINAL_STDOUT
            sys.stderr = _ORIGINAL_STDERR

    _ORIGINAL_EXCEPTHOOK = sys.excepthook
    sys.excepthook = _excepthook
    atexit.register(shutdown)
    return run_id


def summary() -> dict[str, Any]:
    """Aggregate counters for this run."""
    with _LOCK:
        swallows = dict(_SWALLOWS)
        counts = dict(_COUNTS)
    ranked = sorted(swallows.items(), key=lambda item: item[1], reverse=True)
    return {
        "duration_s": round(time.time() - _STARTED_AT, 1) if _STARTED_AT else 0,
        "levels": counts,
        "swallowed_total": sum(swallows.values()),
        "swallowed_sites": len(swallows),
        "top_swallows": [
            {"site": site, "error_type": etype, "where": where, "count": count}
            for (site, etype, where), count in ranked[:40]
        ],
    }


def shutdown() -> None:
    """Flush the tee, write the run summary, close the sink. Idempotent."""
    global _ACTIVE, _SINK
    if not _ACTIVE:
        return
    try:
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, TeeStream):
                stream.flush()
    except Exception:
        pass

    try:
        payload = summary()
        payload["dropped_records"] = getattr(_SINK, "dropped", 0)
        _emit("INFO", "process.end", payload, force=True)
    except Exception:
        pass

    _ACTIVE = False
    try:
        if _SINK is not None:
            _SINK.close()
    except Exception:
        pass
    _SINK = None

    try:
        if _ORIGINAL_STDOUT is not None:
            sys.stdout = _ORIGINAL_STDOUT
        if _ORIGINAL_STDERR is not None:
            sys.stderr = _ORIGINAL_STDERR
    except Exception:
        pass
