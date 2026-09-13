from __future__ import annotations

"""Capture the 652 existing ``print()`` calls without touching their call sites.

Rewriting every print into a structured event is a multi-week job.  Teeing
stdout is a one-line change per entry point and makes every diagnostic the
project already emits durable *today* -- which is the whole point: data has to
start accumulating before anyone can decide what to delete.

The tee also does the cheap structuring that pays off immediately.  This
codebase already prefixes its diagnostics with bracket tags::

    [SEMANTIC-GUARD] cleared=2 cross-wired value(s)
    [PROFILE-BARRIER] repaired=1 at/before ordered cursor
    [EASY-AI] cagri basarisiz (TimeoutError); sana soruluyor

Lifting that tag into its own field turns an unqueryable wall of text into
something ``tools/logs.py`` can count and rank, so you can see which guard
actually fires in production and which is dead weight.
"""

import re
import sys
import threading
from typing import Any, Callable

_TAG_RE = re.compile(r"^\s*\[([A-Z0-9][A-Z0-9 _/-]{1,30})\]\s*")
#: Longest console line kept verbatim. Serialized DOM occasionally lands here.
MAX_LINE = 4000


class TeeStream:
    """File-like proxy: forwards to the real stream, mirrors lines to a sink."""

    def __init__(
        self,
        underlying: Any,
        emit: Callable[[str, str], None],
        *,
        stream_name: str = "stdout",
    ) -> None:
        self._underlying = underlying
        self._emit = emit
        self._stream_name = stream_name
        self._buffer: list[str] = []
        #: RLock: a signal handler that prints re-enters on the same thread
        #: (see sink.JsonlSink).
        self._lock = threading.RLock()

    # -- file protocol -----------------------------------------------------
    def write(self, text: Any) -> int:
        try:
            chunk = text if isinstance(text, str) else str(text)
        except Exception:
            chunk = ""

        try:
            written = self._underlying.write(chunk)
        except Exception:
            # A dead console must not stop the run, and must not stop logging.
            written = len(chunk)

        try:
            self._capture(chunk)
        except Exception:
            pass
        return written if isinstance(written, int) else len(chunk)

    def _capture(self, chunk: str) -> None:
        if not chunk:
            return
        with self._lock:
            self._buffer.append(chunk)
            if "\n" not in chunk:
                # Guard against a runaway producer that never emits a newline.
                if sum(len(part) for part in self._buffer) < MAX_LINE * 4:
                    return
                self._buffer.append("\n")
            # Take the buffer in one store: a re-entrant write landing after
            # this point starts a fresh buffer instead of re-emitting ours.
            pending, self._buffer = self._buffer, []
            lines = "".join(pending).split("\n")
            self._buffer.insert(0, lines.pop())
        for line in lines:
            self._emit_line(line)

    def _emit_line(self, line: str) -> None:
        stripped = line.rstrip()
        if not stripped.strip():
            return
        self._emit(self._stream_name, stripped[:MAX_LINE])

    def flush(self) -> None:
        try:
            with self._lock:
                pending = "".join(self._buffer)
                self._buffer = []
            if pending.strip():
                self._emit_line(pending)
        except Exception:
            pass
        try:
            self._underlying.flush()
        except Exception:
            pass

    def isatty(self) -> bool:
        try:
            return bool(self._underlying.isatty())
        except Exception:
            return False

    def fileno(self) -> int:
        return self._underlying.fileno()

    def writelines(self, lines: Any) -> None:
        for line in lines:
            self.write(line)

    @property
    def encoding(self) -> str:
        return getattr(self._underlying, "encoding", "utf-8")

    def __getattr__(self, name: str) -> Any:
        return getattr(self._underlying, name)


def split_tag(line: str) -> tuple[str, str]:
    """``"[PROFILE-BARRIER] repaired=1"`` -> ``("PROFILE-BARRIER", "repaired=1")``."""
    match = _TAG_RE.match(line)
    if not match:
        return "", line.strip()
    return match.group(1).strip(), line[match.end() :].strip()
